# EFX CUE for Echo and Reverb with the effect off

Why it didn't work on Denon's firmware, why the first fix (V27) did nothing, and why the second one (V28) works.

**[C]** = confirmed in the code or on the mixer, **[H]** = hypothesis. Addresses are RAM addresses of the SH-2A program in DN-X1700
firmware 2.000 (RAM = 0x0C000000 + flash offset - 0x10000).

## Short version

EFX CUE lets you hear an effect in the headphones before the audience does. For Echo and Reverb, Denon's code stops that in two
separate places when the effect is off:

1. **The button.** The press is refused, so the mixer never records that the cue is on.
2. **The sound.** The effect gets no input, and its output is open to the master.

V27 only fixed the second. Its code was waiting for a cue that the button never switched on, so it never ran.
V28 fixes both, and changes how the second one is done.

## What Denon's code does

Echo and Reverb are "tail" effects: when you switch them off, they stop taking in new sound but their output stays open to the
master so the tail can ring out. A cue in that state would play silence, which is probably why the button is blocked [H].

| Place | What it does for Echo (type 1) and Reverb (type 6) |
|---|---|
| EFX CUE button, 0x0C03BD26 (test at 0x0C03BDB4) | Effect off: refuses the press. The cue byte is not set and event 29 is not posted [C] |
| Effect select, 0x0C03C884 and 0x0C03CA14 | Choosing Echo/Reverb on a unit that is off clears a cue that was on [C] |
| EFFECT ON button, 0x0C03CD12 | Switching the effect **off** clears the cue [C] |
| Message builders, such as 0x0C002998 and 0x0C003C22 | Effect off: input closed, output open to the master [C] |

## Why V27 didn't work

V27 put small wrappers around the message builders. When a unit was Echo/Reverb, off **and cued**, they opened the effect's input and
closed its output to the master. The "and cued" part could never be true, because the button had already refused the press [C]. On the
mixer nothing changed.

It was missed because V27's checks started from "the cue is on" and tested what followed. They didn't start from the button press.
The cause was found by running Denon's own button code in a small SH-2A interpreter, which reproduced the refusal.

V27 had a second problem that its first one hid. It made the unit look **on**. With an effect on, the channel's direct path to the
master is closed, because the sound is meant to go through the effect. V27 also closed the effect's output, so the channel would
probably have gone silent on the master while cued [H, from reading the code; it never ran].

## Why V28 works

1. **The button accepts the press.** The test in the button code is replaced so that Echo and Reverb take the same path as every other
   effect. The two clears in effect select are removed the same way.
2. **The unit is treated as a Delay while it is off and cued.** Delay already has the wanted behaviour in that state: effect fed, output
   only in the cue, channel's direct path to the master open. The wrappers set the type byte to Delay, call Denon's builder and put the
   byte back, with interrupts masked for that moment. The mixer's DSP then gets exactly the messages it gets for a Delay [C, compared in the tests].
3. **The routing is sent again on each press.** Denon's cue event only sends the output message (0x81). V28 also re-sends the
   channel, master insert and mic insert routing for that unit, otherwise the effect's input would stay closed.
4. **The output stays closed after the cue is released**, until the effect is next switched on. Without this, whatever was played
   into the effect for the cue would ring out on the master.

The DSP program is not changed, and neither is anything the stick update depends on.

## Behaviour to expect

- **Switching Echo or Reverb off switches its EFX CUE off too. This is normal.** It is Denon's own behaviour (0x0C03CD12), kept on purpose so
  the tail rings out on the master as before. Press EFX CUE again to listen with the effect off.
- If a tail is still ringing on the master when you press EFX CUE, it is cut off there.

## What has been tested

- **On the mixer** (V28, one owner, one unit, 2026-12-31): with the effect off, EFX CUE gives the effect in the cue while the master stays
  dry. Switching the effect on and off again clears the cue, as described above.
- **Only in the build tests:** the output staying closed after release, and master and mic insert routing.
- **Known gap [H, untested]:** two places call the channel builder (0x0C002998) directly and bypass the wrapper: 0x0C001B7C (all channels, after a
  settings change) and 0x0C00218E (start-up). If the first runs while the cue is held, the effect may lose its input until EFX CUE is pressed again.

## If you want to build on this

- Code and tests: [`tools/gen_efxgate.py`](../tools/gen_efxgate.py). Its output is [`patches/ext/203-efx-cue-gate.yaml`](../patches/ext/203-efx-cue-gate.yaml).
- It needs Filter Control and Extra Fixes & Features, whose start-up code installs it.
- V28 is in the web tool's Extra Fixes & Features build since 2026-12-31. Images made before that are V26, where Echo and Reverb still refuse EFX CUE while off.
- The web tool's image has a different checksum from the V28 that was flashed, because the browser compresses the DSP program differently. The unpacked DSP
  program and everything outside that package and the checksum word are identical.
- V27's code is in commit `f5faa14`. Checksums of both images are in the [flash log](flash-log.md).
- The lesson for other patches: trace and test from the button press, not from the state you expect the press to create.
