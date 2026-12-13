#!/usr/bin/env python3
"""Export the openWakeWord feature models to ExecuTorch programs for waked.

The device wake engine (LibreEcho-UI src/adapter/wake_engine_executorch.cpp)
links two ExecuTorch programs into libreecho-waked:

  melspectrogram.pte  from melspectrogram.onnx, input [1, 1, 1760] float audio,
                      output [1, 8, 32] power in dB (the engine applies the
                      80 dB floor and the x/10 + 2 scaling)
  embedding.pte       from embedding_model.onnx, input [1, 76, 32, 1],
                      output [1, 1, 1, 96]

Both are lowered whole to the XNNPACK delegate in fp32, so the weights are the
ONNX weights unchanged and the runtime needs no portable operator kernels. The
word classifier is not exported: waked evaluates it straight from its ONNX
file, so owner-trained models keep working.

Each program is checked against ONNX Runtime before it is written. The export
is deterministic: the pinned inputs and the tool versions in
requirements-executorch.txt produce the same bytes, and --check compares them
with the reviewed copies vendored under build/inputs/reviewed/ (pinned by
digest in build/inputs/public-inputs.json).

Requires the pinned versions in tools/wakeword/requirements-executorch.txt.
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile

import numpy as np
import onnx
import onnxruntime as ort
import torch
from onnx import numpy_helper
from executorch.backends.xnnpack.partition.xnnpack_partitioner import (
    XnnpackPartitioner,
)
from executorch.exir import EdgeCompileConfig, to_edge_transform_and_lower

STOCK_SHA256 = {
    "melspectrogram.onnx":
        "ba2b0e0f8b7b875369a2c89cb13360ff53bac436f2895cced9f479fa65eb176f",
    "embedding_model.onnx":
        "70d164290c1d095d1d4ee149bc5e00543250a7316b59f31d056cff7bd3075c1f",
}
MEL_SAMPLES = 1760   # 480 samples of overlap + one 1280-sample block
MEL_FRAMES = 8
MEL_BINS = 32
EMBEDDING_FRAMES = 76
# Program outputs may differ from ONNX Runtime by float rounding only.
MEL_TOLERANCE_DB = 1e-3
EMBEDDING_TOLERANCE = 1e-4


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def initializers(path):
    return {item.name: torch.from_numpy(numpy_helper.to_array(item).copy())
            for item in onnx.load(path).graph.initializer}


class MelSpectrogram(torch.nn.Module):
    """melspectrogram.onnx up to the dB conversion, same weights.

    The STFT runs as one matmul of the eight 512-sample frames against the
    real and imaginary weights side by side, which XNNPACK runs faster than
    the two strided convolutions. The ONNX graph's final floor
    (max(db, amax(db) - 80)) is applied by the engine: amax over the window
    has no XNNPACK kernel.
    """

    def __init__(self, path):
        super().__init__()
        weights = initializers(path)
        stft = torch.cat((weights["0.stft.conv_real.weight"],
                          weights["0.stft.conv_imag.weight"]))
        self.register_buffer("stft", stft.reshape(514, 512).t().contiguous())
        self.register_buffer("mel", weights["1.melW"].t().contiguous())

    def forward(self, audio):
        rows = audio.reshape(11, 160)
        frames = torch.cat([rows[i:i + 8] for i in range(4)], dim=1)[:, :512]
        spectrum = torch.mm(frames, self.stft).reshape(1, 8, 514)
        real, imag = spectrum[..., :257], spectrum[..., 257:]
        power = real * real + imag * imag
        mel = torch.nn.functional.linear(power, self.mel)
        return torch.log(torch.clamp(mel, min=1e-10)) * (10.0 / 2.3025851)


class OnnxGraph(torch.nn.Module):
    """The embedding model's ONNX graph with static shapes.

    Handles exactly the operators embedding_model.onnx uses and refuses any
    other, so a changed model fails here rather than exporting wrongly.
    """

    def __init__(self, path):
        super().__init__()
        graph = onnx.load(path).graph
        self.values = {}
        for index, item in enumerate(graph.initializer):
            tensor = torch.from_numpy(numpy_helper.to_array(item).copy())
            if tensor.dtype == torch.int64:
                self.values[item.name] = tensor.tolist()
            else:
                name = f"p{index}"
                self.register_buffer(name, tensor)
                self.values[item.name] = name
        self.nodes = [
            (node.op_type, list(node.input), list(node.output),
             {a.name: onnx.helper.get_attribute_value(a) for a in node.attribute})
            for node in graph.node
        ]
        self.input_name = graph.input[0].name
        self.output_name = graph.output[0].name

    def value(self, env, name):
        if name in env:
            return env[name]
        value = self.values[name]
        return getattr(self, value) if isinstance(value, str) else value

    def forward(self, x):
        functional = torch.nn.functional
        env = {self.input_name: x}
        for op, inputs, outputs, attributes in self.nodes:
            args = [self.value(env, name) for name in inputs if name]
            if op == "Reshape":
                y = args[0].reshape([int(d) for d in args[1]])
            elif op == "Conv":
                pads = list(attributes.get("pads", [0, 0, 0, 0]))
                if pads[0] != pads[2] or pads[1] != pads[3]:
                    raise ValueError(f"asymmetric Conv padding {pads}")
                if attributes.get("group", 1) != 1 or list(
                        attributes.get("dilations", [1, 1])) != [1, 1]:
                    raise ValueError("grouped or dilated Conv")
                y = functional.conv2d(
                    args[0], args[1], args[2] if len(args) > 2 else None,
                    stride=tuple(attributes.get("strides", [1, 1])),
                    padding=(pads[0], pads[1]))
            elif op == "LeakyRelu":
                y = functional.leaky_relu(args[0], attributes["alpha"])
            elif op == "Max":
                y = torch.maximum(args[0], args[1])
            elif op == "MaxPool":
                if any(attributes.get("pads", [0])):
                    raise ValueError("padded MaxPool")
                y = functional.max_pool2d(
                    args[0], tuple(attributes["kernel_shape"]),
                    tuple(attributes["strides"]))
            else:
                raise ValueError(f"unexpected operator {op} in embedding_model.onnx")
            env[outputs[0]] = y
        return env[self.output_name]


def reference(path, x):
    session = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    return session.run(None, {session.get_inputs()[0].name: x})[0]


def lower(module, example, output):
    program = torch.export.export(module, (example,))
    lowered = to_edge_transform_and_lower(
        program,
        partitioner=[XnnpackPartitioner()],
        compile_config=EdgeCompileConfig(_check_ir_validity=False),
    ).to_executorch()
    leftovers = sorted({
        str(node.target)
        for node in lowered.exported_program().graph.nodes
        if node.op == "call_function"
        and "executorch_call_delegate" not in str(node.target)
        and "getitem" not in str(node.target)
    })
    if leftovers:
        raise SystemExit(f"{output}: operators outside XNNPACK: {leftovers}")
    with open(output, "wb") as handle:
        handle.write(lowered.buffer)


def check_mel(path, module, rng):
    worst = 0.0
    for scale in (0.0, 30.0, 3000.0, 30000.0):
        audio = (rng.standard_normal((1, MEL_SAMPLES)) * scale).astype(np.float32)
        expected = reference(path, audio)[0, 0]
        with torch.no_grad():
            db = module(torch.from_numpy(audio).view(1, 1, -1)).numpy()[0]
        got = np.maximum(db, db.max() - 80.0)
        if got.shape != (MEL_FRAMES, MEL_BINS) or got.shape != expected.shape:
            raise SystemExit(f"mel shape {got.shape}, ONNX {expected.shape}")
        worst = max(worst, float(np.max(np.abs(got - expected))))
    if worst > MEL_TOLERANCE_DB:
        raise SystemExit(f"mel differs from ONNX Runtime by {worst:.3e} dB")
    return worst


def check_embedding(path, module, rng):
    worst = 0.0
    for _ in range(8):
        x = (rng.standard_normal((1, EMBEDDING_FRAMES, MEL_BINS, 1)) + 1.0)
        x = x.astype(np.float32)
        expected = reference(path, x)
        with torch.no_grad():
            got = module(torch.from_numpy(x)).numpy()
        if got.shape != expected.shape:
            raise SystemExit(f"embedding shape {got.shape}, ONNX {expected.shape}")
        worst = max(worst, float(np.max(np.abs(got - expected))))
    if worst > EMBEDDING_TOLERANCE:
        raise SystemExit(f"embedding differs from ONNX Runtime by {worst:.3e}")
    return worst


PINNED_RECORDS = {
    "melspectrogram.pte": "wakeword-executorch-melspectrogram",
    "embedding.pte": "wakeword-executorch-embedding",
}


def pinned_digests():
    inventory = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "..", "..", "build", "inputs", "public-inputs.json")
    with open(inventory, encoding="utf-8") as handle:
        records = {item["name"]: item for item in json.load(handle)["inputs"]}
    return {name: records[record]["sha256"]
            for name, record in PINNED_RECORDS.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Export the openWakeWord feature models for waked.")
    parser.add_argument("models", help="folder with the stock openWakeWord "
                        "melspectrogram.onnx and embedding_model.onnx")
    parser.add_argument("output", help="folder to write the .pte programs to")
    parser.add_argument("--check", action="store_true",
                        help="fail unless the export matches the digests "
                        "pinned in build/inputs/public-inputs.json")
    args = parser.parse_args(argv)

    for name, digest in STOCK_SHA256.items():
        path = os.path.join(args.models, name)
        if sha256(path) != digest:
            raise SystemExit(f"{path} is not the stock openWakeWord v0.5.1 model")

    torch.manual_seed(0)
    rng = np.random.default_rng(0)
    mel_path = os.path.join(args.models, "melspectrogram.onnx")
    embedding_path = os.path.join(args.models, "embedding_model.onnx")
    mel = MelSpectrogram(mel_path).eval()
    embedding = OnnxGraph(embedding_path).eval()
    report = {
        "mel_max_diff_db": check_mel(mel_path, mel, rng),
        "embedding_max_diff": check_embedding(embedding_path, embedding, rng),
        "torch": torch.__version__,
    }

    os.makedirs(args.output, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.output) as scratch:
        staged = {
            "melspectrogram.pte": (mel, torch.zeros(1, 1, MEL_SAMPLES)),
            "embedding.pte": (embedding,
                              torch.zeros(1, EMBEDDING_FRAMES, MEL_BINS, 1)),
        }
        digests = {}
        for name, (module, example) in staged.items():
            path = os.path.join(scratch, name)
            lower(module, example, path)
            digests[name] = sha256(path)
        if args.check:
            expected = pinned_digests()
            if expected != digests:
                raise SystemExit(
                    "exported programs differ from the pinned digests:\n"
                    f"  pinned   {json.dumps(expected, sort_keys=True)}\n"
                    f"  exported {json.dumps(digests, sort_keys=True)}")
        for name in staged:
            os.replace(os.path.join(scratch, name),
                       os.path.join(args.output, name))
    report["sha256"] = digests
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
