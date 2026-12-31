# Extra Fixes & Features (V28)

Optional extras for the effect section, on top of [Filter Control](filter-control.md). Everything here is
**tested by one owner on one unit**. Same warning as for everything in this repository: flashing can permanently damage the
mixer, the update resets your settings, and nobody here accepts responsibility (see the
[README](../README.md#read-this-first-disclaimer-and-risks)).

## How to get it

Step 3 of the [web tool](https://whatmeansgithub.github.io/DN-X1700/) has a third choice, **USB fix + Filter Control + Extra fixes & features**
(it needs Filter Control, so it includes it). The page builds it in your browser from Denon's own file, which takes a few seconds, and
checks the result against a reference build. The command-line program does not offer it yet.

## What you get

**SEND/RTN with a real Parallel mode.** Denon's SEND/RTN effect (type 13) only does "insert": DRY/WET crossfades between the
dry signal and your external effect. With this patch, the **PARAMETER ON/OFF button** of the effect unit switches a SEND/RTN
unit between two modes (the LED and the time line show INSERT / PARALLEL):

| | Insert (LED off) | Parallel (LED on) |
|---|---|---|
| Dry signal | crossfaded by DRY/WET (stock) | always at full level |
| DRY/WET | dry/wet blend (stock) | **send level** to the external effect: left = nothing, right = full |
| EFFECT ON | stock | on = send open, off = nothing new is sent |
| Return | stock | always open, at the PARAMETER knob (return level), so **tails ring out** when you turn the send down or the effect off |

It works for channels and for the **master** (the master can be assigned to SEND/RTN like a channel). Switching Insert to Parallel
with the effect off does not leak a burst into the external effect.

**Effect tails on Delay.** Turning a Delay off lets its repeats ring out, like Echo and Reverb already did.

**EFX CUE on every effect.** With the effect off, EFX CUE now pre-listens every effect type, not just Delay. Echo and Reverb were added in
V28: [how that works, and why the first attempt did not](efx-cue.md). Switching Echo or Reverb off also switches its EFX CUE off, as on Denon's firmware.
(Exception: SEND/RTN in Insert with the effect off sends nothing to the external effect, which is what avoids the burst above.)

**Time line.** The time bar is scaled to each effect's own range (it used to be scaled to 65 s, so it looked nearly empty for
effects that stop at 8 s), and the millisecond buttons accelerate when held.

## How it works (short)

- The SH-2A program code is patched **in RAM at start-up**, in normal mode only. Nothing the stick update depends on is changed
  (checked at build time by `tools/guard_update_path.py`), Version UP Mode is untouched, and no flash is written at run time.
  The extra code lives in unused flash (0xDF000, 0xDF800 and 0xE0000) and is started from Filter Control's start-up hook, so **this needs Filter Control**.
- The send level is a small DSP routine appended to the mixer's DSP program: after Denon's fader/send stage it multiplies the
  EFX1/EFX2 send buffers by a smoothed gain (no zipper noise, fast fall when closing). The master reaches the external effect over
  a different path (message 0x52); the routine scales that feed too. It does nothing when the level is 1.0.
- The DSP package is repacked with an optimal-parsing deflate (it must fit the original length; about 1.6 KB is spare). The page's result and the
  local zopfli build differ in how the sections are compressed, but every DSP section unpacks to identical content (the page and the tests check this).
- Details of the signal routing that was traced to get here (DSP messages 0x43 and 0x52, the mask bits, why the master needed its
  own treatment) are in the commit history and the generator docstrings (`tools/gen_mixer_ext.py`).

## What has not been verified

- Mic INS (the mic insert on SEND/RTN) was not touched or tested.
- One owner, one unit. Report odd behaviour (clicks, level jumps) in an issue.
- A cue Pre/Post-EQ menu and a cue pop fix were tried and dropped (they are not in this build).
- A DSP change can in principle silence the whole mixer. Update path and stick update are unaffected, so you can always
  flash the plain build back.

## Build

`tools/gen_dsp_sendlvl.py` (DSP, needs the tic6x binutils), `tools/gen_mixer_ext.py`, `tools/gen_disp_ext.py` and `tools/gen_efxgate.py` (SH side, need
sh-elf binutils) generate the patch data from your own copy of Denon's firmware. The DSP patch contains Denon's bytes and is therefore
never committed.
