# Echo Gen 2 Disassembly Guide

This guide explains how to disassemble the Echo Gen 2. Proceed slowly and carefully to avoid damaging the ribbon cable, speaker cable, or other components.

> **You only need this guide if you are soldering a USB cable.** Installing LibreEcho needs nothing shorted, only the USB pins on the bottom and fastboot. With a pogo-pin adapter, remove the outer cover on the base and do not take the device apart. See the [installation guide](../../install/README.md#2-connect-the-device).

## Required tools

- T10 screwdriver
- T8 screwdriver
- Tweezers

## Disassembly

0. Unplug the power adapter. Then hold the fabric outer sleeve firmly and press the large circular recess in the centre of the base with your thumb. 

1. Use the T10 screwdriver to remove the four bolts securing the bottom plate.

	![Removing the bottom-plate bolts](assets/1.jpg)

2. Using the same screwdriver, remove the two bolts securing the PCB. Use the tweezers to gently lift the white plate and release the ribbon cable.

	![Releasing the ribbon cable](assets/2.jpg)

3. Turn the PCB over, then disconnect the speaker cable.

	![Unplugging the speaker cable](assets/3.jpg)

4. Remove the next four bolts to detach the black plate. Take care not to damage the ribbon cable or speaker cable.

	![Removing the black plate](assets/4.jpg)
	![Black plate and cable routing](assets/5.jpg)

5. Carefully remove the black side plate to access the ribbon cable.

	![Accessing the ribbon cable](assets/6.jpg)

6. Use the tweezers, or another thin, flat tool, to apply gentle pressure and lift the speaker. The speaker is secured with adhesive, so proceed carefully to avoid damaging any components.

	![Lifting the speaker](assets/7.jpg)

7. Use the T8 screwdriver to remove the four bolts securing the top plate.

	![Removing the top-plate bolts](assets/8.jpg)

8. Carefully release the ribbon cable from the PCB. Lift the black locking plates before pulling the cable free.

	![Disconnecting the ribbon cable](assets/9.jpg)
	![Ribbon cable connector](assets/10.jpg)

9. Use the tweezers, or another thin, flat tool, to apply gentle pressure and remove the metal shield.

	![Removing the metal plate](assets/11.jpg)
	![Metal shield removed](assets/12.jpg)

10. Solder the USB cable to the AMP-board pads TP15 (D+), TP14 (D−) and TP13 (GND), as described in the [installation guide](../../install/README.md#2-connect-the-device). Do not short any pad or component; current releases install over fastboot.

	![USB cable soldering point](assets/14.jpg)
