<p align="center"><img src="docs/logo.png" alt="Aparejo" width="560"></p>

**Per-game power tuning for the AYN Odin 3 (Armada OS), as a [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin.**

Aparejo finds, for each game, the lowest CPU and GPU clocks that still hold the frame rate you want, and remembers
them. You get the same FPS with less power, less heat and a longer battery, without touching a slider every time
you play.

![Before and after](docs/results.png)

## What it does

- **Per-game profiles.** Your settings are saved for each game and come back on their own when the game starts.
  Outside your profiled games, Armada's own power profile applies as usual.
- **Automatic mode**, pick what is tuned:
  - **Fixed**: CPU and GPU caps you choose by hand.
  - **GPU**: the GPU is kept at the lowest clock that keeps up with the game.
  - **CPU**: the CPU is lowered until the FPS target just holds.
  - **CPU + GPU**: both together (saves the most).
- **FPS target** from 0 to 200 FPS. With a target, every step down is checked against the game's real frame times
  and undone if the game gets slower or starts to stutter.
- **FPS lock**, so the game runs exactly at the target:
  - **Steam** – Steam's own frame limiter (gamescope), switched on for the game and restored when it closes.
  - **MangoHud** – an invisible MangoHud layer inside the game; turns on, off or to a new value with the game running.
    Its **lock type** can be chosen: *Early* (waits before showing each frame: the most even frame pacing, a little
    more input delay; the default) or *Late* (waits after: the lowest input delay, MangoHud's own default).
  - **Game** – leave it to the game's own limiter.
  The lock and the target work in every mode, fixed clocks included.
- **CPU cores.** Choose which cores each game may use, with one tap (all, the big ones + 2, only the big ones) or
  core by core on a small map that shows how busy each one is. Core 0 cannot be switched off by the system, so there
  the game is only kept away from it. Every core comes back when the game closes. In the automatic CPU modes Aparejo
  can also decide by itself: a game that misses its target while the GPU waits is tried on fewer cores, and a game
  that holds it is checked for spare cores that only waste power. Cores stay off only when that is measured to help.
  The power check is made two or three times, ten minutes apart, and once more the next time the game is started; then
  it is settled. The panel shows *Checking…* while a check is still due and *Done* once there is none
  left.

  <img src="docs/cores.png" alt="CPU cores in the Aparejo panel" width="380">

- **Learning.** The clocks found are remembered per game, so the next session starts close to them.
- **Updates.** Aparejo looks for a new release once a day (this can be turned off) and shows a button that installs
  it through Decky. The download is checked against the SHA-256 published by GitHub.
- **Live status** in the panel: FPS, target, CPU and GPU clocks and GPU load.
- **10 languages** (English, Português, Español, Français, Deutsch, Italiano, Русский, 日本語, 한국어, 中文),
  picked from Steam's language.

## Measured results

Whole-device power (USB + battery), 30 FPS target, same scene and save in each comparison, AYN Odin 3, 2026-11-18.

**Yakuza: Like a Dragon** – walking the same street, locked 30 FPS

| | No plugin (Armada "Balanced") | Aparejo (CPU + GPU) | Difference |
|---|---|---|---|
| Power draw | 10.76 W | **8.72 W** | **−2.0 W (−19 %)** |
| Average temperature | 74.5 °C | **66.7 °C** | **−7.8 °C** |
| Peak temperature | 76.8 °C | **70.2 °C** | **−6.6 °C** |
| Average FPS | 30.0 | 29.7 | −0.3 |
| 97th-percentile frame time | 37.3 ms | 39.9 ms | +2.6 ms |
| CPU clocks (small / big) | 1709 / 2231 MHz | 960 / 1173 MHz | found automatically |
| GPU clock | 1100 MHz | 894 MHz | −206 MHz |

The two Yakuza runs are 60–120 s windows from separate sessions on the same night.

**Against the previous release (0.1.6), same session**

| Game | Power 0.1.6 → now | Frame pacing |
|---|---|---|
| Yakuza: Like a Dragon | 9.20 W → 8.72 W (−5 %), −4.1 °C | same |
| The Last of Us (ARM port) | 7.77 W → 7.44 W (−4 %) | slow frames 10 → 5 per minute |
| Sifu (Vela FSR 4 on the NPU) | 4.79 W → 4.40 W (−8 %) | slow frames 9 → 3 per minute |

FPS lock (Yakuza, fixed clocks, 30 FPS): the game's own cap 9.71 W, MangoHud 9.56 W, same frame pacing.

**0.3.0 against 0.2.8, same session** (2026-12-21, camera turning in place)

| Game | Power 0.2.8 → 0.3.0 | FPS | Frames over 50 ms |
|---|---|---|---|
| Judgment, 30 FPS (150 s runs) | 6.70 W → 6.06 and 5.90 W | 30.0 in both | none in either |
| Far Cry 3, 60 FPS (one pair) | 6.94 W → 6.47 W | 60.0 in both | none in either |

## How it works

- **Frame times.** Aparejo reads the frame times gamescope already sends to the Steam performance overlay
  (through a kernel tracepoint on its message queue, without taking the messages away, so the overlay keeps working).
- **GPU.** The GPU clock is locked (min = max) at the lowest step where its average load stays around 85 %.
  It goes up at once when load rises and down one step at a time; each step down is checked against the frames a few
  seconds later and undone, with a temporary floor, if the game got slower or hitched. A per-clock hitch counter and a
  guard against the driver's short fence-deadline boosts keep it from bouncing.
  When the frame rate slips with the CPU already at its ceilings, the GPU gets a higher floor, let go again step by step
  once the scene is over.
- **CPU.** Small and big cores come down together, one step every few seconds, because lowering only one of the two
  saves next to nothing: the scheduler moves the main thread to whichever is faster. The frames are checked four
  times a second. The clocks then rest two steps above the lowest ones that held, so a heavier moment has room.
  A slip raises them at once, a big drop goes straight to the ceilings, and a step that failed is left alone for a
  while (3 min, growing to 30). A single long frame is taken as loading, not as a lack of clocks. No automatic can
  foresee a sudden heavy scene, so a rare short dip is still possible; for none at all use fixed clocks.
- **CPU load.** CPU use is measured per core and per thread. How busy a thread looks does not decide the clocks:
  many games spin while they wait for the next frame. The frames decide.
- **Target relative to the game.** If a game cannot reach the target even at full clocks, Aparejo aims at what the
  game actually does instead, so it still saves power without making it slower.
- **Clean exit.** When the game closes, Armada's power profile and Steam's limiter settings are put back.

## Requirements

- AYN Odin 3 with **Armada OS** in Steam game mode (gamescope). Other Snapdragon handhelds with the same
  sysfs layout may work but are untested.
- Decky Loader 3.x. The plugin runs with root (`"flags": ["root"]`) to read frame times and set clocks.

## Install

1. In Decky's settings, turn on *Developer mode*.
2. In *Developer*, use *Install plugin from URL* with the link of `Aparejo-v0.3.0.zip` from the
   [latest release](../../releases/latest).

Or by hand, from a terminal on the device:

```bash
unzip Aparejo-v0.3.0.zip -d /tmp/aparejo
sudo cp -r /tmp/aparejo/Aparejo ~/homebrew/plugins/
sudo systemctl restart plugin_loader
```

## Use

1. Start a game and open the Aparejo panel in the quick access menu.
2. Turn on **Own settings**, choose **Automatic → CPU + GPU** and an **FPS target** (30 is a good start).
3. Pick how to **lock the FPS**: Steam, MangoHud or the game itself. With MangoHud, also pick its **lock type**
   (*Early* for the smoothest pacing, *Late* for the lowest input delay).
4. Play. In a minute or two the status box shows *stable* and the clocks it found.

The CPU and GPU sliders below are the **ceilings and floor** the automatic mode works within. Keep the CPU ceilings
at Armada's defaults: higher ceilings only make the search start higher.

## Known limitations

- Steam's frame limiter does not hold some native ARM ports (for example The Last of Us port); use MangoHud there.
- MangoHud is added to a game's launch options when its profile is made; it works from the next launch of that game.
- Under Steam's limiter the frame-time spikes gamescope reports are not trusted, so stutter detection relies on FPS
  and the 97th percentile there.
- Fewer cores do not always use less power: the ones left have to work faster. On the games measured the difference
  was small.
- Tested on one device (AYN Odin 3, Armada OS). Reports from other setups are welcome.

## License

MIT
