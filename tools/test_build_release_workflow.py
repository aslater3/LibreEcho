#!/usr/bin/env python3
from pathlib import Path
import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
ROOT=Path(__file__).parents[1]
W=(ROOT/'.github/workflows/build-release.yml').read_text()
PUBLISH=(ROOT/'.github/workflows/publish-release.yml').read_text()
GATE=(ROOT/'.github/workflows/release-gate.yml').read_text()
PUBLIC_WRAPPER=(ROOT/'build/ci/build-public-release.sh').read_text()
STABLE_PUBLISHER=(ROOT/'build/ci/publish-stable-release.sh').read_text()
TOOLCHAIN=(ROOT/'build/ci/build-public-toolchain.sh').read_text()
B=(ROOT/'build/build.sh').read_text()
NEURAL=(ROOT/'build/ci/build-public-neural-deps.sh').read_text()
CACHE_PIN='0400d5f644dc74513175e3cd8d07132dd4860809'
class Tests(unittest.TestCase):
 def test_twrp_output_filters_human_logs_and_preserves_failures(self):
  import os, subprocess, tempfile, textwrap
  # Execute the workflow branch, not a copy of the output filter. The builder
  # is stubbed here; separate artifact rehearsals exercise the real builder.
  fragment=PUBLISH.split('if [[ -f build/ci/prepare-twrp-installs.py ]]; then',1)[1].split('          else',1)[0]
  for count_lines, status in [('asset_count=80',0), ('',0), ('asset_count=80\nasset_count=81',0), ('asset_count=80',1)]:
   with self.subTest(count_lines=count_lines,status=status), tempfile.TemporaryDirectory() as tmp:
    output=Path(tmp)/'output'
    entry=Path(tmp)/'verified-build/run/twrp-builder/src/META-INF/com/google/android/update-binary'
    entry.parent.mkdir(parents=True); entry.write_text('#!/sbin/sh\n'); entry.chmod(0o644)
    env={**os.environ,'GITHUB_OUTPUT':str(output),'TEST_LINES':count_lines,'TEST_STATUS':str(status)}
    script='set -euo pipefail\npython3() { test -x verified-build/run/twrp-builder/src/META-INF/com/google/android/update-binary || return 97; printf "release human log\\ndevice biscuit\\n%s\\n" "$TEST_LINES"; return "$TEST_STATUS"; }\n'+textwrap.dedent(fragment)
    result=subprocess.run(['bash','-c',script],cwd=tmp,env=env,capture_output=True,text=True)
    if count_lines=='asset_count=80' and status==0:
     self.assertEqual(result.returncode,0,result.stderr)
     self.assertEqual(output.read_text(),'asset_count=80\n')
    else:
     self.assertNotEqual(result.returncode,0)
 def test_both_twrp_lanes_restore_exactly_one_artifact_entry(self):
  import os, subprocess, tempfile, textwrap
  fragments=re.findall(r'if \[\[ -f build/ci/prepare-twrp-installs.py \]\]; then\n(.*?)(?:          else|          fi)',PUBLISH,re.S)
  self.assertEqual(len(fragments),2)
  for lane, fragment in enumerate(fragments):
   for count in (0,1,2):
    with self.subTest(lane=lane,count=count), tempfile.TemporaryDirectory() as tmp:
     for index in range(count):
      entry=Path(tmp)/f'verified-build/run{index}/twrp-builder/src/META-INF/com/google/android/update-binary'
      entry.parent.mkdir(parents=True); entry.write_text('#!/sbin/sh\n'); entry.chmod(0o644)
     env={**os.environ,'GITHUB_OUTPUT':str(Path(tmp)/'output')}
     stub='python3() { test -x verified-build/run0/twrp-builder/src/META-INF/com/google/android/update-binary || return 97; printf "asset_count=80\\n"; }\n'
     result=subprocess.run(['bash','-c','set -euo pipefail\n'+stub+textwrap.dedent(fragment)],cwd=tmp,env=env,capture_output=True,text=True)
     self.assertEqual(result.returncode==0,count==1,result.stderr)
 def test_stable_request_reader_accepts_pinned_and_legacy_amonet_shapes(self):
  import json, os, subprocess, tempfile, textwrap
  stable = PUBLISH.split('  publish-stable:', 1)[1]
  step = stable.split('      - name: Read stable release request', 1)[1].split('\n      - ', 1)[0]
  script = textwrap.dedent(step.split('        run: |\n', 1)[1])
  base = dict(channel='stable', version='0.14.0', release_tag='radar-puffin-v0.14.0',
              release_notes='release/radar-puffin-v0.14.0.md', ssh_enabled='0')
  legacy = dict(base, amonet_repository='https://github.com/aslater3/amonet-k32',
                amonet_tag='v1.0.0', amonet_commit='a'*40)
  # (source has build/ci/amonet_pins.py, request, expected exit, expected pinned flag)
  cases = [(True, base, 0, '1'), (False, legacy, 0, '0'),
           (False, base, 1, None), (True, legacy, 1, None),
           (True, dict(base, channel='dev'), 1, None)]
  for pinned, request, status, flag in cases:
   with self.subTest(pinned=pinned, keys=sorted(request), status=status), tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root/'verified-build/run').mkdir(parents=True)
    (root/'verified-build/run/release-request.json').write_text(json.dumps(request))
    if pinned:
     (root/'build/ci').mkdir(parents=True)
     (root/'build/ci/amonet_pins.py').write_text('')
    output = root/'output'
    result = subprocess.run(['bash', '-c', script], cwd=root, capture_output=True, text=True,
                            env={**os.environ, 'GITHUB_OUTPUT': str(output)}, timeout=30)
    self.assertEqual(result.returncode, status, result.stdout+result.stderr)
    if status == 0:
     values = dict(line.split('=', 1) for line in output.read_text().splitlines())
     self.assertEqual(values['amonet_pinned'], flag)
     self.assertEqual(values['release_tag'], 'radar-puffin-v0.14.0')
     self.assertEqual('amonet_commit' in values, not pinned)
  prepare = stable.split('      - name: Prepare signed stable release assets', 1)[1].split('\n      - ', 1)[0]
  self.assertIn('AMONET_PINNED: ${{ steps.request.outputs.amonet_pinned }}', prepare)
  self.assertIn('if [[ "$AMONET_PINNED" != 1 ]]; then', prepare)
  self.assertIn('"${amonet_args[@]}" \\', prepare)
  self.assertNotIn('--amonet-commit "$AMONET_COMMIT" \\', prepare)
 def test_hosted_only(self):
  self.assertNotIn('self-hosted',W); self.assertNotIn('Vaultwarden',W)
  self.assertIn('ports.ubuntu.com/ubuntu-ports', W)
  self.assertIn('apt-get download', W)
  self.assertIn('dpkg-deb -x', W)
  self.assertIn(f'actions/cache/restore@{CACHE_PIN}', W)
  self.assertIn(f'actions/cache/save@{CACHE_PIN}', W)
  self.assertIn('LIBREECHO_COMPONENT_CACHE_ROOT', W)
  self.assertIn('LIBREECHO_REUSE_COMPONENT_CACHE: "1"', W)
  self.assertIn('restore-keys:', W)
  self.assertIn('include-hidden-files: true', W)
  self.assertIn('Build public neural dependencies', W)
  self.assertNotIn('public-neural-deps-', W)
  for variable in (
    'LIBREECHO_WAKE_ET_SOURCE', 'LIBREECHO_ORT_BUILD',
    'LIBREECHO_ORT_PREFIX',
    'LIBREECHO_SHERPA_SOURCE', 'LIBREECHO_SHERPA_PREFIX',
    'LIBREECHO_SPEEX_PREFIX',
  ):
   self.assertIn(variable, W)
  self.assertIn('build/ci/build-public-neural-deps.sh', W)
  self.assertIn('LD_LIBRARY_PATH: ${{ runner.temp }}/armhf-root/usr/lib/x86_64-linux-gnu', W)
  self.assertIn("build/ci/build-public-neural-deps.sh', 'build/inputs/public-inputs.json'", W)
  self.assertNotIn('out/CURRENT', W)
  self.assertIn('runs-on: ubuntu-24.04',W)
 def test_cache_layers(self):
  # Every expensive, input-stable stage is content-keyed so unchanged inputs
  # restore instead of rebuilding. Keys are input fingerprints: any input
  # change (inventory, builder script, compiler bytes, kernel SHA, defconfig)
  # changes the key and forces a rebuild under the new key.
  for key in (
    'libreecho-public-deps-v1-',
    'libreecho-musl-toolchain-v1-',
    'libreecho-neural-deps-v1-',
    'libreecho-kernel-out-v2-parity-radar_puffin-biscuit-',
  ):
   self.assertIn(key, W)
  # The neural cache key binds the exact compiler bytes and the ARMHF root
  # package digest (any package added/removed/updated invalidates it).
  # Components are namespaced per family; the mt8163-arm32 infix is empty.
  self.assertIn('libreecho-components-v6${{ matrix.cache_infix }}-', W)
  self.assertIn('steps.armhf-id.outputs.armhf_cc_sha256', W)
  self.assertIn('steps.armhf-pkg.outputs.armhf_root_digest', W)
  self.assertIn('needs.prepare-public-inputs.outputs.armhf_root_digest', W)
  self.assertIn('linux-libc-dev-armhf-cross', W)
  # The kernel cache key binds kernel SHA, compiler bytes, and defconfig.
  self.assertIn('needs.resolve-and-preflight.outputs.linux_sha', W)
  self.assertIn('mt8163_arm32_defconfig', W)
  # A cold kernel output generates defconfig automatically; a restored cache
  # must not pass --defconfig, which invalidates the object tree and rebuilds
  # the entire kernel despite a cache hit.
  public_release = (ROOT/'build/ci/build-public-release.sh').read_text()
  self.assertNotIn('build.sh" --defconfig', public_release)
  self.assertIn('Normalize Linux source mtimes for kernel cache reuse', W)
  self.assertIn('git -C sources/linux ls-files -z', W)
  self.assertIn("grep -qxF '# CONFIG_LIBREECHO_DEV_RECOVERY_MARKER is not set'", B)
  # Component cache is saved even when the build fails (entries are stored
  # atomically per component); the kernel object tree is saved only after a
  # complete successful build.
  self.assertIn('if: always() && steps.restore-components.outputs.cache-hit', W)
  self.assertIn('if: success() && steps.restore-kernel.outputs.cache-hit', W)
  # The AirPlay sysroot is staged in build-family as a full ARMHF glibc
  # dependency closure (apt --download-only with dependency resolution),
  # and the deps cache layer excludes it (derived, not fetched).
  self.assertIn('Stage public ARMHF AirPlay sysroot', W)
  self.assertIn('install --download-only --reinstall -y', W)
  self.assertIn('-o APT::Install-Recommends=false', W)
  self.assertIn('AirPlay sysroot closure is incomplete', W)
  self.assertIn('libsodium-dev libgcrypt20-dev zlib1g-dev', W)
  # zlib1g-dev is required transitively: FFmpeg's static archives inject
  # -lz into shairport-sync's final link; assert the dev side is present.
  self.assertIn('"$sysroot/usr/lib/arm-linux-gnueabihf/libz.a"', W)
  self.assertIn('"$sysroot/usr/lib/arm-linux-gnueabihf/libz.so"', W)
  self.assertIn('"$sysroot/usr/include/zlib.h"', W)
  # The AirPlay sysroot must NOT seed the cross-layout glibc packages:
  # they install a second glibc under usr/arm-linux-gnueabihf/ that
  # conflicts with the native armhf layout the builders link against.
  self.assertIn('Do not seed libc6-dev-armhf-cross', W)
  self.assertIn('linux-libc-dev-armhf-cross here: they install a second glibc', W)
  # Noble is usrmerge: libc's dev linker script references /lib/arm-linux-
  # gnueabihf/libc.so.6; with --sysroot ld resolves it inside the sysroot,
  # which needs the usrmerge symlinks dpkg-deb -x never creates. A dynamic
  # link probe fails closed before AirPlay consumes the sysroot.
  self.assertIn('ln -sfn "usr/$merged" "$sysroot/$merged"', W)
  # alsa-topology-conf ships real /lib/firmware; the usrmerge handling must
  # merge real top-level dirs into usr/ (not fail closed on them).
  self.assertIn('cp -a "$sysroot/$merged/." "$sysroot/usr/$merged/"', W)
  self.assertIn('"$sysroot/usr/lib/firmware/skl_hda_dsp_generic-tplg.bin"', W)
  self.assertIn('airplay-sysroot-probe', W)
  # The sysroot must never contain a cross-layout glibc tree (it would
  # shadow the native armhf glibc and reintroduce bare /usr/arm-linux-
  # gnueabihf GROUP paths that only resolve behind the hosted anchor).
  self.assertIn('ERROR: airplay sysroot contains a cross-layout tree: usr/arm-linux-gnueabihf', W)
  # The probes must reproduce the consumers' exact link lines (-L into the
  # sysroot's native lib dir); a bare probe without -L falls through to
  # armhf-root's cross libc.so GROUP paths and fails before the anchor.
  self.assertIn('-L"$sysroot/usr/lib/arm-linux-gnueabihf"', W)
  self.assertIn('ELF 32-bit LSB pie executable, ARM', W)
  self.assertIn('ELF 32-bit LSB executable, ARM', W)
  # Hosted-runner substitutions for host-only defaults: AirPlay C++ compiler
  # comes from the staged ARMHF root, and ALSA runtime data plus its Debian
  # copyright records come from the staged sysroot (which carries
  # alsa-ucm-conf / alsa-topology-conf, Recommends skipped under
  # Install-Recommends=false).
  self.assertIn('LIBREECHO_AIRPLAY_CXX: ${{ runner.temp }}/armhf-root/usr/bin/arm-linux-gnueabihf-g++', W)
  self.assertIn('LIBREECHO_AIRPLAY_ALSA_DATA: ${{ runner.temp }}/public-deps/airplay-sysroot/usr/share/alsa', W)
  self.assertIn('LIBREECHO_AIRPLAY_ALSA_DATA_COPYRIGHT: ${{ runner.temp }}/public-deps/airplay-sysroot/usr/share/doc/libasound2-data/copyright', W)
  self.assertIn('LIBREECHO_AIRPLAY_ALSA_UCM_COPYRIGHT: ${{ runner.temp }}/public-deps/airplay-sysroot/usr/share/doc/alsa-ucm-conf/copyright', W)
  self.assertIn('zlib1g-dev alsa-ucm-conf alsa-topology-conf', W)
  self.assertIn('"$sysroot/usr/share/alsa/ucm2"', W)
  self.assertIn('"$sysroot/usr/share/doc/alsa-ucm-conf/copyright"', W)
  # The UI daemons (and AirPlay's CROSS_PREFIX) build with the staged ARMHF
  # glibc cross, not the musl toolchain: the musl driver has no default
  # include path in the staged layout, so bare invocations from the UI
  # Makefile cannot find stdint.h/time.h there.
  self.assertIn('LIBREECHO_UI_CROSS: ${{ runner.temp }}/armhf-root/usr/bin/arm-linux-gnueabihf-', W)
  self.assertNotIn('LIBREECHO_UI_CROSS: ${{ runner.temp }}/toolchain/usr/bin/armv7-alpine-linux-musleabihf-', W)
  # TTS voices are derived at build time from the pinned upstream Piper
  # voices (rhasspy/piper-voices rev ea046e84): upstream blob + reviewed
  # metadata_props. The derived hashes must equal the contract in
  # tts-voice-metadata.json (same as package_feature.sh), and each voice
  # gets its own env var — never both pointing at one file.
  self.assertIn('Derive reviewed TTS voice models', W)
  self.assertIn('python3 build/ci/derive-tts-model.py --deps-root "$RUNNER_TEMP/public-deps"', W)
  self.assertIn('LIBREECHO_TTS_NORTHERN_MALE_MODEL: ${{ runner.temp }}/public-deps/northern-male.derived.onnx', W)
  self.assertIn('LIBREECHO_TTS_FEMALE_MODEL: ${{ runner.temp }}/public-deps/southern-female.derived.onnx', W)
  self.assertIn('LIBREECHO_TTS_TOKENS: ${{ runner.temp }}/public-deps/tts-tokens.txt', W)
  self.assertIn('LIBREECHO_TTS_ESPEAK_DATA: ${{ runner.temp }}/public-deps/neural/espeak-ng-data', W)
  self.assertNotIn('LIBREECHO_TTS_FEMALE_MODEL: ${{ runner.temp }}/public-deps/northern-male', W)
  # Flite ships as source only; the neural dependency builder compiles the
  # static ARM32 archives into the neural cache and build.sh stages them
  # into the source tree at the path the UI Makefile links from.
  self.assertIn('LIBREECHO_FLITE_SOURCE: ${{ runner.temp }}/public-deps/flite-source', W)
  self.assertIn('LIBREECHO_FLITE_ROOT: ${{ runner.temp }}/public-deps/neural/flite-root', W)
  self.assertIn('FLITE_BUILT_ROOT="${LIBREECHO_FLITE_ROOT:?ERROR: set LIBREECHO_FLITE_ROOT explicitly}"', B)
  self.assertIn('libflite_cmu_us_slt.a', NEURAL)
  # Kernel UAPI headers are exported (linux/, asm/, asm-generic/) from the
  # locked kernel source; component builders link against the exported tree,
  # not the raw source root.
  self.assertIn('Export Linux UAPI headers', W)
  self.assertIn('headers_install INSTALL_HDR_PATH="$RUNNER_TEMP/kernel-uapi"', W)
  self.assertIn('LIBREECHO_ADBD_KERNEL_HEADERS: ${{ runner.temp }}/kernel-uapi/include', W)
  # qemu-arm-static is staged from a digest-pinned deb so the wpa/connectivity
  # runtime contract checks can execute built ARM binaries on the runner.
  self.assertIn('Stage qemu-arm-static for runtime contract checks', W)
  self.assertIn('qemu-user-static_8.2.2+ds-0ubuntu1.18_amd64.deb', W)
  self.assertIn('5bb397f66063efa349f6fd5cb3b68cd96f29edd0994e4ba5115cf0859a716bf0', W)
  # The DTB contract verifier requires fdtget; stage the digest-pinned dtc
  # and libfdt debs into host-bin (already on PATH).
  self.assertIn('Stage device-tree tools for the DTB contract', W)
  self.assertIn('device-tree-compiler_1.7.0-2build1_amd64.deb', W)
  self.assertIn('libfdt1_1.7.0-2build1_amd64.deb', W)
  self.assertIn('b2c1e8c86f18b6bda26408f92bfb9ec1a1e40bfdc41f1034600ccd68e82d2ed7', W)
  self.assertIn('274d20dfab9d6b216b5de85446a93f6ce5b2cd82c847b8dfdc508577f76eb96a', W)
  self.assertNotIn('LIBREECHO_ADBD_KERNEL_HEADERS: ${{ github.workspace }}/sources/linux', W)
  self.assertIn('libasound2-data', W)
  # Exec bits are restored across the full staged closure: toolchain
  # libexec (cc1), ARMHF usr/bin and usr/sbin (avahi/dbus daemons), and
  # host-tools/bin (plistutil), because download-artifact strips them.
  self.assertIn('find "$RUNNER_TEMP/toolchain/libexec" "$RUNNER_TEMP/toolchain/usr/libexec" -type f -exec chmod 0755 {} +', W)
  self.assertIn('find "$RUNNER_TEMP/armhf-root/usr/libexec/gcc-cross/arm-linux-gnueabihf/13" -type f -exec chmod 0755 {} +', W)
  # The staged ARMHF binutils are dynamically linked against -armhf libs
  # inside the extracted root; the runner host lacks them, so the build
  # step must export LD_LIBRARY_PATH (host-bin too, for libfdt.so.1).
  self.assertIn('LD_LIBRARY_PATH: ${{ runner.temp }}/armhf-root/usr/lib/x86_64-linux-gnu${{ matrix.family == \'mt8167-arm64\' && format', W)
  self.assertIn("}}:${{ runner.temp }}/host-bin", W)
  self.assertIn('"$RUNNER_TEMP/armhf-root/usr/sbin"', W)
  self.assertIn('find "$RUNNER_TEMP/public-deps/host-tools/bin" -type f -exec chmod 0755 {} +', W)
  # Host build tools missing from the ubuntu-24.04 runner image are staged
  # digest-pinned into host-bin: xxd (AirPlay) and mksquashfs/unsquashfs
  # (feature payloads), plus the mksquashfs runtime libraries.
  self.assertIn('Stage host build tools (xxd, mksquashfs, cpio)', W)
  self.assertIn('xxd_9.1.0016-1ubuntu7.20_amd64.deb', W)
  self.assertIn('abe2a776ec6472e6b9b0a8497d3c2e8007f9863092dfd1448f4a68d0c25af750', W)
  self.assertNotIn('xxd_9.1.0016-1ubuntu7.19_amd64.deb', W)
  self.assertNotIn('6e78203acd7886ee1b91e1e80f673d02e6dc3b55b04e64ebcd6bedc42b9d16bc', W)
  self.assertIn('87fae263846bab255d4a51ad9fc623685497ad830db60758dde39589c9fdadcb', W)
  self.assertIn('e0d13be155013138b8db4cfe68212b866080af661c78302c2eab0d2f9d0d454e', W)
  self.assertIn('b3c7bb97baf1a5dabe0c672ebdc94724bdcd7251790152cfa4314efda5696817', W)
  # The glibc dev linker scripts bake absolute /usr/arm-linux-gnueabihf
  # paths; anchor the staged closure there so configure link probes work.
  self.assertIn('Anchor ARMHF sysroot at its packaged absolute paths', W)
  self.assertIn('sudo ln -sfT "$RUNNER_TEMP/armhf-root/usr/arm-linux-gnueabihf" /usr/arm-linux-gnueabihf', W)
  self.assertIn('armhf-anchor-probe', W)
  # Autotools cross builds (wakeword SpeexDSP configure) discover the
  # compiler from PATH; the shim exposes only prefixed cross tools so the
  # host binutils are never shadowed.
  self.assertIn('Expose ARMHF cross tools on PATH', W)
  self.assertIn('armhf-cross-shim', W)
  self.assertIn('!${{ runner.temp }}/public-deps/airplay-sysroot', W)
  self.assertIn('!${{ runner.temp }}/public-deps/neural', W)
  # Restored inputs are skipped; only cold paths rebuild and re-save.
  self.assertIn("if: steps.restore-deps.outputs.cache-hit != 'true'", W)
  self.assertIn("if: steps.restore-toolchain.outputs.cache-hit != 'true'", W)
  self.assertIn("if: steps.restore-neural.outputs.cache-hit != 'true'", W)
  # Cold-path saves are gated on success so a failed fetch/build never
  # stores partial output under the real key.
  self.assertIn("if: success() && steps.restore-deps.outputs.cache-hit", W)
  self.assertIn("if: success() && steps.restore-toolchain.outputs.cache-hit", W)
  self.assertIn("if: success() && steps.restore-neural.outputs.cache-hit", W)
 def test_vendored_ca_contract(self):
  # The assistant feature packager rejects any CA bundle except the reviewed
  # 2026-06-01 bundle (digest c0c940a0...). The hosted pipeline must vendor
  # those exact bytes in the repository and fail closed on their digest,
  # never copying the runner's live system bundle (which drifts with runner
  # image updates).
  import hashlib, json
  inv = json.loads((ROOT/'build/inputs/public-inputs.json').read_text())
  ca = [e for e in inv['inputs'] if e['name']=='ca-certificates'][0]
  notice = [e for e in inv['inputs'] if e['name']=='ca-certificates-notice'][0]
  self.assertEqual(ca['kind'], 'reviewed-vendored-input')
  self.assertEqual(ca['sha256'], 'c0c940a0e30d859783f7f130868d8082e79936ff0b41a0b1098ac7f98909263b')
  self.assertEqual(ca['url'], 'vendored://reviewed/ca-certificates-20260601.crt')
  self.assertEqual(notice['sha256'], 'e85e1bcad3a915dc7e6f41412bc5bdeba275cadd817896ea0451f2140a93967c')
  # Vendored bytes exist and match the pinned digests exactly.
  for rec in (ca, notice):
    src = ROOT/'build/inputs'/rec['url'][len('vendored://'):]
    self.assertTrue(src.is_file(), src)
    self.assertEqual(hashlib.sha256(src.read_bytes()).hexdigest(), rec['sha256'])
  # Fetcher has no remaining runner-copy path.
  fpd = (ROOT/'build/ci/fetch-public-deps.py').read_text()
  self.assertIn('reviewed-vendored-input', fpd)
  self.assertIn('stage_vendored', fpd)
  self.assertNotIn('RUNNER_SOURCES', fpd)
  self.assertNotIn('/etc/ssl/certs/ca-certificates.crt', fpd)
 def test_vendored_connectivity_contract(self):
  # The connectivity helpers carry a byte-exact recovery-image contract
  # (CONNECTIVITY_HELPERS in build_recovery_image.py). They were built by
  # the dedicated lane's Alpine 15.2.0 chroot compiler and cannot be
  # reproduced by the hosted toolchain, so the public pipeline vendors the
  # reviewed bytes and stages them fail-closed instead of rebuilding.
  import hashlib
  vendored_dir = ROOT/'build/inputs/reviewed/connectivity'
  contract = {
    'wmt_configure': (25744, 'e0ff85f0ac2cb2b98718556470444cafd1fcd8865cdba27aa67e2c7d7a3303e0'),
    'wmt_responder': (21648, '46170ddc1d1ddf21a85ec16df129aac47a258a439bc9e6ed061d1e5942aa48eb'),
    'wmt_bt_on': (21648, '985320b270149cd27bc59d7f34d0da829817f225a4e712037633517c843cc745'),
    'wmt_stock_compat': (21648, '7e3afe31b706029ebf6e271f5cda6e3880cfc5b184abb052a190662759708c87'),
    'wmt_launcher': (21648, '65cb5c0c49bb61aec657c114cf67269e398bf41ff7b70a4abb8eb0ec36ff2c99'),
  }
  for name, (size, sha) in contract.items():
    src = vendored_dir/name
    self.assertTrue(src.is_file(), src)
    data = src.read_bytes()
    self.assertEqual(len(data), size)
    self.assertEqual(hashlib.sha256(data).hexdigest(), sha)
  self.assertTrue((vendored_dir/'connectivity-source.json').is_file())
  self.assertIn('stage-reviewed-connectivity.py', B)
  self.assertIn('--vendored "$PIPELINE/inputs/reviewed/connectivity"', B)
  self.assertIn('--tools-dir "$TOOLS_DIR"', B)
  self.assertIn('--tree "reviewed-connectivity=$PIPELINE/inputs/reviewed/connectivity"', B)
  # The vendored path must not invoke the musl toolchain rebuild anymore.
  self.assertNotIn('build_connectivity_helpers.sh', B)
 def test_stable_publisher_installs_reviewed_verifier_closure(self):
  import os, subprocess, tempfile, textwrap, venv
  stable = PUBLISH.split('  publish-stable:', 1)[1]
  self.assertEqual(stable.count('LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256: ${{ vars.LIBREECHO_OTA_EXPECTED_PUBLIC_KEY_SHA256 }}'), 3)
  marker = '      - name: Install reviewed OTA verification dependencies'
  self.assertIn(marker, stable)
  self.assertIn("python-version: '3.11'", stable)
  self.assertLess(stable.index('actions/setup-python@'), stable.index(marker))
  self.assertLess(stable.index(marker), stable.index('Prepare signed stable release assets'))
  step = stable.split(marker, 1)[1].split('\n      - ', 1)[0]
  script = textwrap.dedent(step.split('        run: |\n', 1)[1])
  for guard in ('--no-index', '--require-hashes',
                '--find-links "$wheelhouse"', '--requirement "$wheelhouse/requirements.txt"'):
   self.assertIn(guard, script)
  # Replay the shipped step in an isolated interpreter with no ambient PyNaCl.
  with tempfile.TemporaryDirectory() as directory:
   envroot = Path(directory)/'venv'
   venv.EnvBuilder(with_pip=True).create(envroot)
   env = dict(os.environ, PATH=str(envroot/'bin')+os.pathsep+os.environ['PATH'],
              GITHUB_WORKSPACE=str(ROOT.resolve()), PYTHONNOUSERSITE='1')
   env.pop('PYTHONPATH', None)
   before = subprocess.run([str(envroot/'bin/python'), '-c', 'import nacl'],
                           env=env, capture_output=True, timeout=10)
   self.assertNotEqual(before.returncode, 0)
   installed = subprocess.run(['bash', '-c', script], env=env, cwd=ROOT,
                              capture_output=True, text=True, timeout=90)
   self.assertEqual(installed.returncode, 0, installed.stdout+installed.stderr)
   verified = subprocess.run([str(envroot/'bin/python'), '-c',
       'from nacl.signing import SigningKey; k=SigningKey.generate(); '
       'assert k.verify_key.verify(k.sign(b"test fixture")) == b"test fixture"'],
       env=env, capture_output=True, text=True, timeout=10)
   self.assertEqual(verified.returncode, 0, verified.stderr)

 def test_reviewed_signing_dependencies_are_downloaded_before_install(self):
  build_image = W.index('  build-family:')
  download = W.index('name: public-deps-${{ needs.resolve-and-preflight.outputs.source_set_id }}', build_image)
  install = W.index('Install reviewed OTA signing dependency closure', build_image)
  self.assertLess(download, install)

 def test_triggers_and_jobs(self):
  self.assertIn("branches: [main, 'release/**']",W); self.assertIn("cron: '17 3 * * *'",W); self.assertIn('workflow_dispatch:',W); self.assertIn('build_purpose:',W); self.assertIn('sandbox_signing:',W); self.assertNotIn('update_channel:',W); self.assertIn('release_version:',W); self.assertIn('signing_mode:',W)
  self.assertIn('pull_request) PURPOSE=sandbox; SIGNING_MODE=github ;;', W)
  self.assertIn("'dev-release'", W)
  self.assertEqual(W.count("- '**/*.md'"), 2)
  self.assertEqual(W.count("- 'docs/**'"), 2)
  self.assertIn('prepare-public-inputs:',W); self.assertNotIn('publish-dev:',W); self.assertNotIn('publish-production:',W)
  self.assertIn('name: libreecho-${{ steps.dev-build-name.outputs.value }}',W)
  self.assertIn('path: ${{ runner.temp }}/libreecho-build/out/runs/*',W)
  self.assertIn('release-source-commits.txt', W)
  self.assertIn('ref="${GITHUB_REF_NAME#release/}"',W)
  self.assertIn('PRODUCT_SHA: ${{ needs.resolve-and-preflight.outputs.product_sha }}',W)
  self.assertIn('"${PRODUCT_SHA:0:7}"',W)
  self.assertNotIn('"${GITHUB_SHA:0:7}"',W)
  self.assertIn('LIBREECHO_UPDATE_CHANNEL: ${{ needs.resolve-and-preflight.outputs.channel }}',W)
  self.assertIn("workflows: ['Hosted LibreEcho build and release']", PUBLISH)
  self.assertNotIn("github.event.workflow_run.event == 'push'", PUBLISH)
  self.assertIn("github.event.workflow_run.event == 'workflow_dispatch'", PUBLISH)
  self.assertNotIn("github.event.workflow_run.event == 'schedule'", PUBLISH)
  self.assertIn("github.event.workflow_run.head_branch == 'main'", PUBLISH)
  self.assertIn('prepare-dev-release.py', PUBLISH)
  self.assertIn('make_latest=false', PUBLISH)
  self.assertIn('CC-BY-NC-SA-4.0 (noncommercial and ShareAlike)', PUBLISH)
  self.assertIn('TTS voice assets remain CC-BY-SA-4.0', PUBLISH)
  self.assertIn('-F draft=true', PUBLISH)
  self.assertIn('-F draft=false', PUBLISH)
  self.assertIn('dev_release=ALREADY_PUBLISHED', PUBLISH)
  self.assertNotIn('radar-puffin-nightly-', PUBLISH)
  self.assertNotIn('nightly', PUBLISH)
  self.assertIn('--release-kind development', PUBLISH)
  self.assertIn('group: publish-hosted-dev-channel', PUBLISH)
  self.assertIn('cancel-in-progress: false', PUBLISH)
  self.assertIn('-f ref="refs/tags/$tag" -f sha="$HEAD_SHA"', PUBLISH)
  self.assertIn("'.object.type == \"commit\" and .object.sha == $sha'", PUBLISH)
  self.assertIn('EXPECTED_ASSET_COUNT: ${{ steps.prepare.outputs.asset_count }}', PUBLISH)
  self.assertIn('test "${#assets[@]}" -eq "$EXPECTED_ASSET_COUNT"', PUBLISH)
  self.assertIn("needs.route-publication.outputs.channel == 'dev'", PUBLISH)
  self.assertIn("needs.route-publication.outputs.channel == 'stable'", PUBLISH)
  self.assertIn('python3 build/ci/release_route.py', PUBLISH)
  self.assertIn('python3 build/ci/publish_dev_pointer.py', PUBLISH)
  self.assertIn('prepare-stable-release.py', PUBLISH)
  self.assertIn('publish-stable:', PUBLISH)
  self.assertIn("github.event.workflow_run.event == 'workflow_dispatch'", PUBLISH)
  self.assertNotIn('aslater3/LibreEcho-Build', PUBLISH)
  self.assertIn('component_ref="$GITHUB_REF_NAME"', W)
  self.assertIn('coordinated component ref is missing', W)
  self.assertIn('Install reviewed OTA signing dependency closure', W)
  self.assertIn('--no-index', W)
  self.assertIn('--find-links "$wheelhouse"', W)
  self.assertIn('--require-hashes', W)
  self.assertIn('--requirement "$wheelhouse/requirements.txt"', W)
  self.assertIn('(cd "$deps" && sha256sum -c SHA256SUMS)', W)
  self.assertNotIn('pip install --disable-pip-version-check PyNaCl==1.5.0', W)
  self.assertIn('Verify stable UI version marker', W)
  self.assertIn('UI VERSION=', W)
  self.assertIn('"$GITHUB_BASE_REF" == release/*', W)
  self.assertIn('component_ref="$GITHUB_BASE_REF"', W)

 def test_build_purpose_resolver(self):
  import os, subprocess, tempfile, textwrap
  step = W.split('      - id: resolve\n', 1)[1].split('\n  contract-checks:', 1)[0]
  script = textwrap.dedent(step.split('        run: |\n', 1)[1])
  # Execute the entire resolver with deterministic remote refs, not copied logic.
  script = script.replace('python3 build/ci/resolve-source-set.py',
                          'python3 "'+str(ROOT/'build/ci/resolve-source-set.py')+'"')
  script = script.replace('python3 build/ci/ota_v2_inputs.py', 'python3 "'+str(ROOT/'build/ci/ota_v2_inputs.py')+'"')
  stub = 'git() { printf "%s\trefs/heads/test\n" '+('a'*40)+'; }\n'
  VALIDATED = 'radar-puffin-build-'+'a'*7+'-'+'b'*16+'-'+'c'*16
  cases = [
   ('pull_request', 'main', '', '', '', 'sandbox', 'github', 'dev', True),
   ('push', 'main', '', '', '', 'sandbox', 'github', 'dev', True),
   ('push', 'release/0.14.0', '', '', '', 'sandbox', 'github', 'dev', True),
   ('schedule', 'main', '', '', '', 'sandbox', 'github', 'dev', True),
   ('workflow_dispatch', 'main', '', '', '', 'sandbox', 'github', 'dev', True),
   ('workflow_dispatch', 'main', 'dev', 'unsigned', '', 'dev', 'local', 'dev', True),
   ('workflow_dispatch', 'release/0.14.0', 'sandbox', 'signed', '', 'sandbox', 'local', 'dev', True),
   ('workflow_dispatch', 'release/0.14.0', 'dev', 'unsigned', '', 'dev', 'local', 'dev', True),
   ('workflow_dispatch', 'release/0.14.0', 'prd', 'unsigned', '0.14.0', 'prd', 'local', 'stable', True, VALIDATED),
   ('workflow_dispatch', 'release/0.14.0', 'prd', 'unsigned', '0.14.0', '', '', '', False),
   ('workflow_dispatch', 'release/0.14.0', 'prd', 'unsigned', '0.14.0', '', '', '', False, 'radar-puffin-v0.13.0'),
   ('workflow_dispatch', 'release/0.14.0', 'dev', 'unsigned', '', '', '', '', False, VALIDATED),
   ('workflow_dispatch', 'main', 'prd', 'unsigned', '0.14.0', '', '', '', False),
   ('workflow_dispatch', 'main', 'dev', 'signed', '', '', '', '', False),
   ('workflow_dispatch', 'main', 'prd', 'signed', '0.14.0', '', '', '', False),
   ('workflow_dispatch', 'main', 'unknown', 'unsigned', '', '', '', '', False),
   ('workflow_dispatch', 'main', 'sandbox', 'unknown', '', '', '', '', False),
   ('workflow_dispatch', 'main', 'dev', 'unsigned', '0.14.0', '', '', '', False),
  ]
  import json
  script = script.replace('sys.path.insert(0,"build/ci")', 'sys.path.insert(0,'+json.dumps(str(ROOT/'build/ci'))+')')
  for event, ref, purpose, signing, version, expected, mode, channel, success, *validated in cases:
   with self.subTest(event=event, ref=ref, purpose=purpose, signing=signing), tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp)/'output'
    notes = Path(tmp)/'release/radar-puffin-v0.14.0.md'
    notes.parent.mkdir(); notes.write_text('# LibreEcho radar-puffin v0.14.0\n')
    env = dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_REF='refs/heads/'+ref,
               GITHUB_REF_NAME=ref, GITHUB_BASE_REF='main', GITHUB_OUTPUT=str(out),
               PRODUCT_SHA='b'*40, BUILD_PURPOSE_INPUT=purpose, SANDBOX_SIGNING_INPUT=signing,
               RELEASE_VERSION=version, SSH_ENABLED_INPUT='disabled',
               OTA_FORMAT_INPUT='v3', OTA_RELEASE_INPUT='',
               PR_HEAD_REPOSITORY='', GITHUB_REPOSITORY='aslater3/LibreEcho', GITHUB_HEAD_REF='test',
               GITHUB_RUN_ID='1', GITHUB_RUN_ATTEMPT='1',
               VALIDATED_DEV_BUILD=validated[0] if validated else '')
    result = subprocess.run(['bash', '-c', stub+script], cwd=tmp, env=env,
                            capture_output=True, text=True)
    self.assertEqual(result.returncode == 0, success, result.stdout+result.stderr)
    if success:
     outputs = dict(line.split('=', 1) for line in out.read_text().splitlines())
     self.assertEqual(outputs['purpose'], expected)
     self.assertEqual(outputs['signing_mode'], mode)
     self.assertEqual(outputs['channel'], channel)
     self.assertEqual(outputs['ssh_enabled'], '0')

 def test_release_request_records_boolean_publication_intent(self):
  import json, os, subprocess, tempfile, textwrap
  step = W.split('      - name: Record release request and public OTA key', 1)[1].split('\n      # Ship', 1)[0]
  body = step.split("<<'PY'\n", 1)[1].split('          PY', 1)[0]
  for purpose in ('sandbox', 'dev', 'prd'):
   with self.subTest(purpose=purpose), tempfile.TemporaryDirectory() as tmp:
    request = Path(tmp)/'release-request.json'
    env = dict(os.environ, BUILD_PURPOSE=purpose,
               RELEASE_CHANNEL='stable' if purpose == 'prd' else 'dev',
               RELEASE_VERSION='', RELEASE_NOTES='', TARGETS='radar_puffin',
               REQUESTED_TARGETS='radar_puffin,lidar', SSH_ENABLED='0')
    result = subprocess.run(['python3', '-c', textwrap.dedent(body), str(request)],
                            env=env, capture_output=True, text=True)
    self.assertEqual(result.returncode, 0, result.stderr)
    data = json.loads(request.read_text())
    self.assertEqual(data['purpose'], purpose)
    self.assertEqual(data['targets'], ['radar_puffin'])
    self.assertEqual(data['requested_targets'], ['radar_puffin', 'lidar'])
    self.assertIs(data['publish'], purpose != 'sandbox')
    self.assertEqual(data['schema'], 'libreecho-release-request-v1')

 def test_purpose_artifact_and_pointer_wiring(self):
  self.assertIn("retention-days: ${{ needs.resolve-and-preflight.outputs.purpose == 'sandbox' && 3 || 7 }}", W)
  self.assertIn('"purpose": os.environ["BUILD_PURPOSE"]', W)
  self.assertIn('"publish": os.environ["BUILD_PURPOSE"] != "sandbox"', W)
  # v3: the discovery pointer is never advanced by the automated publisher;
  # only the manual, hardware-validated advance-v3-pointer dispatch moves it.
  auto = PUBLISH.split('  publish-hosted-dev:', 1)[1].split('  publish-stable:', 1)[0]
  self.assertNotIn('publish_dev_pointer.py', auto)
  manual = PUBLISH.split('  advance-v3-pointer:', 1)[1].split('  route-publication:', 1)[0]
  self.assertIn("inputs.advance_pointer == true", manual)
  self.assertIn('--advance-pointer true', manual)

 def test_release_branch_dev_uses_release_component_refs(self):
  start = W.index('          component_ref=main')
  end = W.index('          python3 build/ci/resolve-source-set.py', start)
  selection = W[start:end]
  self.assertIn('elif [[ "$GITHUB_REF" == refs/heads/release/* ]]; then', selection)
  self.assertIn('component_ref="$GITHUB_REF_NAME"', selection)

 def test_wake_pr_pairs_only_trusted_015_siblings(self):
  import subprocess, textwrap
  start = W.index('          component_ref=main')
  script = textwrap.dedent(W[start:W.index('          for ref_spec in', start)])
  script += 'printf "%s %s %s" "$platform_ref" "$linux_ref" "$ui_ref"\n'
  repo, branch = 'aslater3/LibreEcho', 'feature/executorch-wake-engine'
  for owner, base, head, event, paired in (
      (repo, 'release/0.15.0', branch, 'pull_request', True),
      ('fork/LibreEcho', 'release/0.15.0', branch, 'pull_request', False),
      (repo, 'release/0.14.8', branch, 'pull_request', False),
      (repo, 'release/0.15.0', branch+'-other', 'pull_request', False),
      (repo, 'release/0.15.0', branch, 'workflow_dispatch', False)):
   with self.subTest(owner=owner, base=base, head=head, event=event):
    env = dict(GITHUB_REPOSITORY=repo, PR_HEAD_REPOSITORY=owner,
               GITHUB_BASE_REF=base, GITHUB_HEAD_REF=head, GITHUB_EVENT_NAME=event,
               GITHUB_REF='refs/heads/'+base, GITHUB_REF_NAME=base)
    refs = subprocess.check_output(['bash','-eu','-c',script], env=env, text=True)
    sibling = head if paired else base
    self.assertEqual(refs, f'{sibling} {base} {sibling}')

 def test_feature_pr_uses_immutable_sibling_component_heads(self):
  self.assertIn('candidate_stem="${GITHUB_HEAD_REF%-product}"', W)
  self.assertIn('platform_ref="${candidate_stem}-platform"', W)
  self.assertIn('ui_ref="${candidate_stem}-ui"', W)
  self.assertIn('ref: ${{ needs.resolve-and-preflight.outputs.platform_sha }}', W)
  self.assertIn('LIBREECHO_PLATFORM_SRC: ${{ github.workspace }}/platform-source', W)
  # The candidate checkout must also reach the canonical Platform parser,
  # which reads LIBREECHO_PLATFORM_SOURCE; exporting only the test-suite name
  # would silently fall back to the Product adapter.
  self.assertIn('LIBREECHO_PLATFORM_SOURCE: ${{ github.workspace }}/platform-source', W)

 def test_prepare_public_inputs_authenticates_patches_from_pinned_platform_checkout(self):
  # The whole-inventory fetch stages a patched archive tree, so it must
  # authenticate the Product patch mirror from the Platform checkout pinned to
  # the resolved platform_sha (never a mutable ref) and pass those exact
  # lock/patch paths to the fetch step.
  start = W.index('  prepare-public-inputs:')
  end = W.index('  build-family:', start)
  job = W[start:end]
  checkout = job[job.index('Check out pinned Platform patch inventory'):job.index('Fetch public input inventory')]
  fetch = job[job.index('Fetch public input inventory'):job.index('Save fetched public inputs cache')]
  self.assertIn('repository: aslater3/LibreEcho-Platform', checkout)
  self.assertIn('ref: ${{ needs.resolve-and-preflight.outputs.platform_sha }}', checkout)
  self.assertNotIn('ref: main', checkout)
  self.assertIn('path: platform-source', checkout)
  self.assertIn("if: steps.restore-deps.outputs.cache-hit != 'true'", checkout)
  self.assertIn('test -f "$platform_sendspin/SOURCE.lock"', fetch)
  self.assertIn('test -d "$platform_sendspin/patches"', fetch)
  self.assertIn('--source-lock "$platform_sendspin/SOURCE.lock"', fetch)
  self.assertIn('--patch-dir "$platform_sendspin/patches"', fetch)

 def test_release_gate_triggers_cover_gate_inputs(self):
  # Files consumed by the release gate must trigger it when changed directly;
  # otherwise a checker or bootstrap change can bypass its own validation.
  for path in (
    "tools/check-public-metadata.py",
    "tools/run-one-shot.sh",
  ):
   self.assertEqual(GATE.count(f"- '{path}'"), 2)
 def test_release_lanes_and_ota_boundaries(self):
  self.assertIn('LIBREECHO_OTA_SIGNING_MODE', W)
  self.assertIn('LIBREECHO_OTA_SIGNING_KEY_HEX', W)
  self.assertNotIn('LIBREECHO_SSH_ROOT_PASSWORD_HASH', W)
  self.assertIn('LIBREECHO_SSH_ENABLED', W)
  self.assertNotIn('Materialize protected SSH root password hash', W)
  self.assertIn('dropbear_sha256', (ROOT/'build/ci/prepare-dev-release.py').read_text())
  self.assertIn('scp_sha256', (ROOT/'build/ci/prepare-dev-release.py').read_text())
  self.assertIn('stable-release', W)
  self.assertIn('local) ;;', PUBLIC_WRAPPER)
  self.assertIn('stable releases require local OTA signing', PUBLIC_WRAPPER)
  self.assertIn('libreecho-${RELEASE_TAG}.ota.tar', STABLE_PUBLISHER)
  self.assertIn('prerelease=false', STABLE_PUBLISHER)
  self.assertIn('make_latest=true', STABLE_PUBLISHER)
  self.assertNotIn('LibreEcho-Build', PUBLISH)
  self.assertIn('generate-release-notes.py', PUBLISH)
  self.assertIn('Cross-repository included changes', (ROOT/'build/ci/generate-release-notes.py').read_text())
  self.assertIn('CC-BY-NC-SA-4.0', (ROOT/'build/ci/generate-release-notes.py').read_text())
  self.assertIn('No local release command', (ROOT/'build/README.md').read_text())
  self.assertIn('stable release requires authored release notes', W)
  self.assertIn('stable release-notes title must match the requested version', W)
  self.assertIn('IFS= read -r release_notes_title <"$RELEASE_NOTES"', W)
  self.assertNotIn('checked-in release-notes file is required', (ROOT/'build/README.md').read_text())

 def test_dev_adb_tcp_is_channel_scoped_and_cache_bound(self):
  self.assertTrue('if [[ "$UPDATE_CHANNEL" == dev ]]; then\n  ADBD_TCP_PORT=5555\nelse\n  ADBD_TCP_PORT=0\nfi' in B, 'channel-specific port policy missing')
  self.assertTrue('--value "tcp_port=$ADBD_TCP_PORT"' in B, 'cache does not bind port')
  self.assertTrue('--tcp-port "$ADBD_TCP_PORT"' in B, 'adbd builder does not receive port')

 def test_ssh_enabled_default(self):
  # Manual selection keeps the non-dispatch gate.
  field = W.split('      ssh_enabled:', 1)[1].split('      release_version:', 1)[0]
  self.assertIn('default: enabled', field)
  self.assertIn('options: [disabled, enabled]', field)
  self.assertIn("SSH_ENABLED_INPUT: ${{ inputs.ssh_enabled || 'disabled' }}", W)
  self.assertIn("needs.resolve-and-preflight.outputs.ssh_enabled == '1'", W)
  self.assertNotIn('LIBREECHO_SSH_ROOT_PASSWORD_HASH', W)

 def test_nightly_release_tag_is_accepted(self):
  installer = (ROOT/'tools/libreecho-install.py').read_text()
  self.assertIn('(?:nightly|build)-[0-9a-f-]+', installer)
  # Concurrency is scoped per event and ref (independent PR lanes), and
  # running builds are never cancelled.
  self.assertIn('github.head_ref || github.ref',W); self.assertIn('cancel-in-progress: false',W)
  self.assertNotIn('queue: max',W)
  self.assertIn('build/ci/build-public-release.sh',W); self.assertIn('fetch-public-deps.py',W)
  self.assertIn('GNU_SITE = https://ftp.gnu.org/gnu', TOOLCHAIN)
  self.assertIn('MUSL_SITE = https://www.musl-libc.org/releases', TOOLCHAIN)
  self.assertIn('curl -4 -L --fail --retry 5 --retry-all-errors', TOOLCHAIN)
  self.assertIn('curl is required for public toolchain downloads', TOOLCHAIN)
  # GCC resolves cc1 via ../libexec relative to the driver; the usr/bin
  # compiler copies need the libexec tree staged beside them.
  self.assertIn('cp -a "$OUT/libexec" "$OUT/usr/libexec"', TOOLCHAIN)
  # The Alpine musl SONAME patch is staged into musl-cross-make's patches/
  # and bound into the toolchain cache key.
  self.assertIn('patches/musl-1.2.6/50-alpine-soname.diff', TOOLCHAIN)
  self.assertIn('build/inputs/musl-alpine-soname.diff', W)
  self.assertIn('"$RUNNER_TEMP/toolchain/usr/libexec"', W)
  # GCC also needs <prefix>/lib/gcc/<target>/<ver> (internal includes,
  # libgcc) and <prefix>/arm-linux-musleabihf/bin (target binutils)
  # beside the usr/bin drivers; missing them yields stdc-predef.h and
  # host-'as' failures.
  self.assertIn('cp -a "$OUT/lib/gcc" "$OUT/usr/lib/gcc"', TOOLCHAIN)
  self.assertIn('cp -a "$OUT/arm-linux-musleabihf/bin" "$OUT/usr/arm-linux-musleabihf/bin"', TOOLCHAIN)
  self.assertIn('"$RUNNER_TEMP/toolchain/usr/arm-linux-musleabihf/bin"', W)
  # Hygiene flags shrink the toolchain, but only the deterministic
  # post-install strip pass keeps volatile build paths out of libgcc's
  # DWARF (component contracts reject binaries carrying /home/ paths).
  self.assertIn('COMMON_CONFIG += CFLAGS="-g0 -Os -ffile-prefix-map=', TOOLCHAIN)
  self.assertIn('=/usr/src/musl-cross-make', TOOLCHAIN)
  self.assertIn('objcopy" --strip-debug "$archive"', TOOLCHAIN)
  self.assertIn('ranlib" "$archive"', TOOLCHAIN)
  self.assertIn('--strip-debug "$OUT/arm-linux-musleabihf/lib/libc.so"', TOOLCHAIN)
  for package in ('gcc-13-arm-linux-gnueabihf-base', 'gcc-13-cross-base',
                  'cpp-13-arm-linux-gnueabihf', 'libgcc-13-dev-armhf-cross',
                  'libgcc-s1-armhf-cross', 'libstdc++6-armhf-cross',
                  'libstdc++-13-dev-armhf-cross', 'libc6-armhf-cross'):
   self.assertIn(package, W)
  for action in re.findall(r'uses:\s*([^\s]+)',W): self.assertRegex(action,r'@[0-9a-f]{40}$')
 def test_shared_mdns_runtime_is_acquired_and_verified_without_airplay(self):
  # The shared discovery runtime is boot-contained: it is built and verified
  # independently of AirPlay feature selection, from an exact public package
  # lock, and its corresponding-source/notice closure is a fail-closed gate.
  lock_path = ROOT/'build/inputs/mdns-packages.lock.json'
  offers_path = ROOT/'build/inputs/mdns-source-offers.json'
  self.assertTrue((ROOT/'build/ci/mdns_runtime.py').is_file())
  self.assertTrue((ROOT/'build/ci/mdns-runtime-key.sh').is_file())
  # Exact acquisition: pinned versions, an isolated apt state/cache, and the
  # public ports.ubuntu.com pattern reused rather than a second archive.
  self.assertIn('libreecho-mdns-packages-v1-', W)
  self.assertIn('Acquire exact shared mDNS dependency packages', W)
  self.assertIn('python3 build/ci/mdns_runtime.py apt-spec --lock build/inputs/mdns-packages.lock.json', W)
  self.assertIn('python3 build/ci/mdns_runtime.py fetch-missing', W)
  self.assertLess(W.index('mdns_runtime.py fetch-missing'), W.index('python3 build/ci/mdns_runtime.py verify'))
  self.assertIn('-o Dir::Etc::sourceparts=-', W)
  self.assertIn('-o Dir::State::lists="$apt_root/lists"', W)
  self.assertIn('-o Dir::Cache::archives="$archives"', W)
  self.assertIn('-o Dir::State::status="$empty_status"', W)
  self.assertIn('-o APT::Architecture=armhf', W)
  self.assertIn('-o APT::Install-Recommends=false', W)
  self.assertIn('ports.ubuntu.com/ubuntu-ports noble main universe multiverse restricted', W)
  # Exact archive hash and package/version/source/architecture provenance is
  # recorded on both the cold and restored cache paths.
  self.assertIn('Record exact shared mDNS package provenance', W)
  self.assertIn('--source-map "$RUNNER_TEMP/mdns-packages-provenance/mdns-packages-source-map.json"', W)
  self.assertIn('name: mdns-packages-${{ needs.resolve-and-preflight.outputs.source_set_id }}', W)
  self.assertIn('name: mdns-packages-provenance-${{ needs.resolve-and-preflight.outputs.source_set_id }}', W)
  self.assertIn('path: ${{ runner.temp }}/mdns-packages', W)
  self.assertIn('path: ${{ runner.temp }}/mdns-packages-provenance', W)
  # The Platform runtime builder/verifier are invoked from the pinned Platform
  # checkout, and the Product closure gate runs before the image build.
  self.assertIn('Build and verify the shared mDNS discovery runtime', W)
  self.assertIn('sources/platform/tools/mt8163-arm32/mdns/build_runtime.py', W)
  self.assertIn('sources/platform/tools/mt8163-arm32/mdns/verify_runtime.py', W)
  self.assertIn('build/ci/mdns_runtime.py closure', W)
  self.assertIn('--source-offers build/inputs/mdns-source-offers.json', W)
  self.assertIn('LIBREECHO_MDNS_RUNTIME_ROOT: ${{ runner.temp }}/mdns-runtime', W)
  self.assertIn('LIBREECHO_MDNS_RUNTIME_SOURCE_MAP: ${{ runner.temp }}/mdns-runtime-provenance.json', W)
  self.assertIn('LIBREECHO_MDNS_RUNTIME_MANIFEST_SHA256: ${{ steps.mdns-runtime.outputs.mdns_runtime_manifest_sha256 }}', W)
  # Run the production init wrapper with the real packaged ARM daemons. The
  # image is digest-pinned and the wrapper must create its own machine ID,
  # sockets, pidfile, and lifecycle state inside the disposable namespace.
  self.assertIn('Run production shared mDNS startup under QEMU', W)
  self.assertIn('tools/mt8163-arm32/mdns/test_packaged_runtime.py', W)
  self.assertIn('--init-wrapper "$GITHUB_WORKSPACE/sources/platform/tools/mt8163-arm32/initramfs/libreecho-mdnsd"', W)
  self.assertIn('busybox@sha256:b7f3d86d6e84fc17718c48bcde1450807faa2d56704205c697b4bd5df7b9e29f', W)
  self.assertIn('--qemu "$RUNNER_TEMP/host-bin/qemu-arm-static"', W)
  # The runtime stage carries no feature-selection condition and no channel
  # condition: it must run for every build that produces an image.
  step = W.split('      - name: Build and verify the shared mDNS discovery runtime', 1)[1].split('\n      - ', 1)[0]
  self.assertNotIn('if:', step)
  self.assertNotIn('FEATURES_ENABLED', step)
  # No private or host path is committed anywhere in the workflow.
  self.assertNotIn('/home/', W)
  # The shared runtime uses its own resolved-path identity, not the AirPlay
  # sysroot identity, and existing AirPlay wiring is untouched.
  self.assertIn('"$PIPELINE/ci/mdns-runtime-key.sh" "$MDNS_RUNTIME_ROOT" "$TOOLS_DIR/mdns"', B)
  self.assertIn('record_component_identity mdns-runtime "$MDNS_RUNTIME_KEY"', B)
  self.assertIn('airplay-sysroot-key.sh', B)
  self.assertIn('LIBREECHO_AIRPLAY_SYSROOT: ${{ runner.temp }}/public-deps/airplay-sysroot', W)
  # The image contract re-verifies and records the runtime outside the
  # feature-enabled conditions, and exports the runtime plus its manifest and
  # provenance identity to the recovery-image builder and independent verifier.
  marker = '=== verifying the shared mDNS discovery runtime contract ==='
  self.assertIn(marker, B)
  contract = B[B.index(marker):B.index('BUILDER="$IMAGE_TOOLS_DIR/build_recovery_image.py"', B.index(marker))]
  self.assertNotIn('FEATURES_ENABLED', contract)
  self.assertIn('mdns-runtime-verify.log', contract)
  self.assertIn('mdns-runtime-provenance.json', contract)
  self.assertIn('export LIBREECHO_MDNS_RUNTIME_ROOT="$MDNS_RUNTIME_ROOT"', contract)
  self.assertIn('export LIBREECHO_MDNS_RUNTIME_MANIFEST_SHA256="$MDNS_RUNTIME_MANIFEST_SHA256"', contract)
  for variable in ('LIBREECHO_MDNS_RUNTIME_ROOT', 'LIBREECHO_MDNS_RUNTIME_SOURCE_MAP',
                   'LIBREECHO_MDNS_RUNTIME_MANIFEST_SHA256'):
   self.assertIn(variable, PUBLIC_WRAPPER)
  self.assertIn('--manifest-sha256 "$MDNS_RUNTIME_MANIFEST_SHA256"', B)
  # The lock and the corresponding-source offer index are committed inputs and
  # cover exactly one source set; the closure gate is the only writer of
  # source_offer_verified.
  import importlib.util
  spec = importlib.util.spec_from_file_location('mdns_runtime', ROOT/'build/ci/mdns_runtime.py')
  assert spec and spec.loader
  module = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(module)
  records = module.load_lock(lock_path)
  offers = module.load_source_offers(offers_path, records)
  self.assertEqual({offer['source'] for offer in offers}, {record['source'] for record in records})
  self.assertIn("'source_offer_verified': True", (ROOT/'build/ci/mdns_runtime.py').read_text())
  self.assertIn("'source_offer_verified': False", (ROOT/'build/ci/mdns_runtime.py').read_text())
  # The user-facing release note records that HA discovery no longer needs an
  # AirPlay installation, without claiming hardware acceptance.
  note = (ROOT/'release/radar-puffin-v0.14.0.md').read_text()
  self.assertIn('Home Assistant discovery no longer requires an AirPlay installation', note)
  self.assertIn('no longer require an AirPlay payload', note)
  self.assertIn('not a second responder', note)

class SshOptionTests(unittest.TestCase):
 """SSH ships only the WebUI-account bundle, without build credentials."""

 SSH_BLOCK_START='case "$SSH_ENABLED" in'

 @staticmethod
 def _ssh_validation_block():
  start=B.index(SshOptionTests.SSH_BLOCK_START)
  end=B.index('\nesac\n',start)+len('\nesac\n')
  return B[start:end]

 def _run_ssh_validation(self,enabled):
  script=(f'SSH_ENABLED={enabled}\n'
          f'{self._ssh_validation_block()}\n'
          'echo VALIDATION_OK\n')
  return subprocess.run(['bash','-c',script],capture_output=True,text=True)

 def test_enabled_and_disabled_ssh_are_valid(self):
  for enabled in ('0','1'):
   with self.subTest(enabled=enabled):
    result=self._run_ssh_validation(enabled)
    self.assertEqual(0,result.returncode,result.stderr)
    self.assertIn('VALIDATION_OK',result.stdout)

 def test_ssh_enabled_value_must_be_binary(self):
  result=self._run_ssh_validation('2')
  self.assertEqual(1,result.returncode)
  self.assertIn('must be 0 or 1',result.stderr)

 def test_no_root_password_materialization_or_build_input(self):
  self.assertNotIn('LIBREECHO_SSH_ROOT_PASSWORD_HASH',W)
  self.assertNotIn('SSH_ROOT_PASSWORD_HASH',B)
  self.assertNotIn('ssh-root-password-hash',W)

 def test_documentation_describes_saved_switch_and_persistent_host_key(self):
  flat=' '.join((ROOT/'build/README.md').read_text().split())
  self.assertIn('saved WebUI SSH switch',flat)
  self.assertIn('protected host key across reboots',flat)
  self.assertIn('No root password enters the build',flat)


class SshInputInventoryTests(unittest.TestCase):
 """The SSH build needs three pinned inputs, and must be handed the fetched
 copies rather than a path under the build root that nothing populates."""

 # Mirrors the Platform builder's EXPECTED_* pins. If the builder's pins move,
 # this fails here instead of at the end of a hosted build.
 SSH_INPUTS={
  'dropbear-2026.93.tar.bz2':'310a6087952897c182efbe16088fa0c4d07c467e850a22699472137278fabf09',
  'libcrypt-dev_4.4.36-4build1_armhf.deb':'58010a8f588477dae4444f3b92636ef4e02aa2d21ab4587d33702299163a5380',
  'libcrypt1_4.4.36-4build1_armhf.deb':'198990e999add09e21b0ab3522c94333a0e135656c7f00960f534cec15477a74',
 }

 def test_inventory_carries_every_ssh_builder_input(self):
  records=json.loads((ROOT/'build/inputs/public-inputs.json').read_text())['inputs']
  by_filename={record['url'].rsplit('/',1)[-1]:record for record in records}
  for filename,digest in self.SSH_INPUTS.items():
   with self.subTest(input=filename):
    self.assertIn(filename,by_filename)
    record=by_filename[filename]
    self.assertEqual(digest,record['sha256'])
    self.assertTrue(record['url'].startswith('https://'))
    self.assertEqual('cleared',record['redistribution'])
    self.assertTrue(record['license'])

 def test_build_passes_the_fetched_inputs_to_the_ssh_builder(self):
  block=B.split('DROPBEAR_BUILDER=',1)[1].split('DROPBEAR_OUTPUT=',1)[0]
  for variable in ('DROPBEAR_SOURCE_ARCHIVE','DROPBEAR_LIBCRYPT_DEV_PACKAGE',
                   'DROPBEAR_LIBCRYPT_RUNTIME_PACKAGE'):
   with self.subTest(variable=variable):
    self.assertIn(f'{variable}="$INPUTS/',block)
  for filename in self.SSH_INPUTS:
   self.assertIn(f'/{filename}"',block)

 def test_build_points_the_ssh_builder_at_the_pipeline_toolchain(self):
  # The builder defaults to /usr/bin/arm-linux-gnueabihf-, which a hosted runner
  # does not have. $CROSS is the pipeline's own ARMHF prefix, and the workflow
  # is what points it at the relocated shim.
  block=B.split('DROPBEAR_BUILDER=',1)[1].split('DROPBEAR_OUTPUT=',1)[0]
  self.assertIn('DROPBEAR_CROSS_PREFIX="$CROSS"',block)
  self.assertIn('CROSS="${CROSS:-/usr/bin/arm-linux-gnueabihf-}"',B)
  self.assertIn('CROSS: ${{ runner.temp }}/armhf-root/usr/bin/arm-linux-gnueabihf-',
                (ROOT/'.github/workflows/build-release.yml').read_text())

 def test_ssh_bundle_passes_what_the_image_builder_requires(self):
  # build_recovery_image.py accepts exactly --ssh-enabled/--dropbear/
  # --dropbearkey/--scp and rejects an enabled bundle missing any of them.
  block=B.split('ssh_builder_args=(\n',1)[1].split('ssh_verifier_args=(\n',1)[0]
  self.assertIn('--ssh-enabled',block)
  self.assertIn('--dropbear "$DROPBEAR_OUTPUT/dropbear"',block)
  self.assertIn('--dropbearkey "$DROPBEAR_OUTPUT/dropbearkey"',block)
  self.assertIn('--scp "$DROPBEAR_OUTPUT/scp"',block)
  # The image has root login disabled, so no root password argument exists.
  self.assertNotIn('--ssh-root-password-hash',B)

 def test_ssh_verifier_expects_all_three_binaries(self):
  block=B.split('ssh_verifier_args=(\n',1)[1].split('\nfi',1)[0]
  self.assertIn('--expected-dropbear-sha256',block)
  self.assertIn('--expected-dropbearkey-sha256',block)
  self.assertIn('--expected-scp-sha256',block)
  self.assertIn('-f "$DROPBEAR_OUTPUT/scp"',B)

 def test_documentation_denies_root_login(self):
  flat=' '.join((ROOT/'build/README.md').read_text().split())
  self.assertIn('root login disabled',flat)
  self.assertNotIn('accepts password-only root login',flat)

 def test_dropbear_is_only_built_when_ssh_is_enabled(self):
  self.assertIn('if [[ "$SSH_ENABLED" == 1 ]]; then',B[:B.index('DROPBEAR_BUILDER=')][-400:])


 def _family_job(self):
  # build-family is the last job in the workflow.
  return W[W.index('  build-family:\n'):]

 def _family_steps(self):
  parts=re.split(r'\n(?=      - )', self._family_job())
  # Drop comment-only lines so prose in a comment cannot stand in for a step.
  steps=[p for p in parts if p.startswith('      - ')]
  return ['\n'.join(l for l in p.split('\n') if not l.lstrip().startswith('#')) for p in steps]

 def _run_family_selector(self, targets):
  # Execute the selector step as written, not a copy of its logic.
  step=W.split('      - name: Select build families\n',1)[1].split('      - id: resolve',1)[0]
  script=textwrap.dedent(step.split('        run: |\n',1)[1])
  script=script.replace('python3 build/ci/validate-targets.py',
                        'python3 "'+str(ROOT/'build/ci/validate-targets.py')+'"')
  with tempfile.TemporaryDirectory() as tmp:
   out=Path(tmp)/'out'
   env={**os.environ,'GITHUB_OUTPUT':str(out),'TARGETS_INPUT':targets}
   result=subprocess.run(['bash','-c',script],cwd=tmp,env=env,capture_output=True,text=True,timeout=120)
   self.assertEqual(result.returncode,0,result.stderr)
   line=out.read_text().strip()
   self.assertTrue(line.startswith('build_families='),line)
   return json.loads(line.split('=',1)[1])['include']

 def test_arm32_leg_keeps_cache_keys_and_artifact_names(self):
  self.assertEqual(self._run_family_selector('radar_puffin,biscuit'),
                   [{'family':'mt8163-arm32','targets':'radar_puffin,biscuit',
                     'artifact_suffix':'','cache_infix':''}])
  self.assertEqual(self._run_family_selector('radar_puffin')[0]['artifact_suffix'],'')
  steps={p.split('\n',1)[0]:p for p in self._family_steps()}
  kernel=steps['      - name: Compute kernel cache key']
  # The arm32 key literal and printf body are unchanged from build-image.
  self.assertIn("printf 'kernel_key=libreecho-kernel-out-v2-parity-radar_puffin-biscuit-%s-%s-%s-%s\\n' \\",kernel)
  self.assertIn('sha256sum "$RUNNER_TEMP/armhf-root/usr/bin/arm-linux-gnueabihf-gcc-13"',kernel)
  self.assertIn('sources/linux/arch/arm/configs/mt8163_arm32_defconfig',kernel)
  self.assertIn("if: matrix.family == 'mt8163-arm32'",kernel)
  # Artifact names are the old names with an empty arm32 suffix.
  self.assertIn('name: libreecho-${{ steps.dev-build-name.outputs.value }}${{ matrix.artifact_suffix }}',W)
  self.assertIn('name: build-failure-evidence-${{ github.run_id }}-${{ github.run_attempt }}${{ matrix.artifact_suffix }}',W)
  self.assertIn('libreecho-components-v6${{ matrix.cache_infix }}-${{ runner.os }}-',W)

 def test_families_are_independent(self):
  job=self._family_job()
  header=job.split('    runs-on:',1)[0]
  self.assertIn('needs: [resolve-and-preflight, prepare-public-inputs, contract-checks]',header)
  self.assertIn('fail-fast: false',header)
  self.assertIn('matrix: ${{ fromJSON(needs.resolve-and-preflight.outputs.build_families) }}',header)
  # No job depends on a family leg, so one leg cannot block the other's artifacts.
  self.assertNotIn('needs.build-family',W)
  self.assertNotIn('needs: build-family',W)
  # Family-keyed caches: the arm64 kernel and cross keys never equal the arm32 key.
  self.assertIn('kernel_key=libreecho-kernel-out-v3-%s-%s-%s-%s-%s-%s',W)
  self.assertIn('"${{ matrix.family }}" \\',W)
  self.assertIn('libreecho-aarch64-cross-v1-${{ runner.os }}-',W)
  self.assertIn('steps.kernel-key.outputs.kernel_key || steps.kernel-key-aarch64.outputs.kernel_key',W)
  # Target-scoped values come from the leg, never the dispatch input.
  self.assertNotIn("inputs.targets || 'radar_puffin'",job)
  self.assertEqual(job.count('${{ matrix.targets }}'),5)

 def test_aarch64_steps_run_only_in_arm64_leg(self):
  guard="matrix.family == 'mt8167-arm64'"
  aarch64_steps=[]
  for step in self._family_steps():
   name=step.split('\n',1)[0]
   if 'aarch64' not in step:
    continue
   # Shared steps may read an arm64-only output; only the steps named for it are guarded.
   if 'aarch64' not in name.lower() and name!='      - name: Build image and features':
    continue
   aarch64_steps.append(name)
   if name=='      - name: Build image and features':
    # Shared step: its only aarch64 reference is the arm64-guarded linker path.
    self.assertIn("LD_LIBRARY_PATH: ${{ runner.temp }}/armhf-root/usr/lib/x86_64-linux-gnu${{ "+guard+" && format(':{0}/aarch64-root/usr/lib/x86_64-linux-gnu', runner.temp) || '' }}:${{ runner.temp }}/host-bin",step)
    self.assertEqual(step.count('aarch64'),step.count(guard))
    continue
   header=step.split('\n        run:',1)[0].split('\n        uses:',1)[0]
   self.assertIn(guard,header,f'{name} must be guarded by {guard}')
  self.assertTrue(aarch64_steps)
  # The Radar linker path never gains the aarch64 root.
  self.assertNotIn('aarch64-root/usr/lib/x86_64-linux-gnu:${{ runner.temp }}/host-bin',W)
  # The aarch64 cross is fetched in the family leg, not in the shared prepare job.
  prepare=W[W.index('  prepare-public-inputs:'):W.index('  build-family:')]
  self.assertNotIn('aarch64',prepare)

if __name__=='__main__': unittest.main()
