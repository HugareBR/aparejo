<p align="center"><img src="docs/logo.png" alt="Aparejo" width="560"></p>

**Per-game power tuning for handhelds running Armada OS, as a [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin.**

While you play, Aparejo works out the lowest CPU and GPU clocks that still hold the frame rate you want, many times a
second. You get the same FPS with less power, less heat and a longer battery, without touching a slider every time
you play.

![Before and after](docs/results.png)

## What it does

- **Per-game profiles.** The first time you open a game, its profile is already in the panel, and empty: nothing is limited,
  nothing is automatic and no clock is touched until you change something there. From then on your settings are saved for that
  game and come back on their own when it starts. Outside games, and in the games you turn it off for, Armada's own power profile
  applies as usual.
- **Automatic mode**, pick what is tuned:
  - **Fixed**: CPU and GPU caps you choose by hand.
  - **GPU**: the GPU is kept at the lowest clock that keeps up with the game.
  - **CPU**: the CPU is kept at the lowest clock that does the game's work in time for the FPS target.
  - **CPU + GPU**: both together (saves the most).
- **FPS target** from 0 to 200 FPS. With a target, the clocks are judged by the game's real frame times: a step down
  of the GPU is undone if the game gets slower or starts to stutter, and a frame that is late because of the CPU
  raises its clocks at once.
- **FPS lock**, so the game runs exactly at the target:
  - **Steam** – Steam's own frame limiter (gamescope), switched on for the game and restored when it closes. It only holds
    rates that divide the screen's Hz evenly: 60, 30, 20 or 15 FPS on a 60 Hz screen. For 40, 45 or 50 there, use MangoHud.
  - **MangoHud** – an invisible MangoHud layer inside the game; turns on, off or to a new value with the game running.
    Its **lock type** can be chosen: *Early* (waits before showing each frame: the most even frame pacing, a little
    more input delay; the default) or *Late* (waits after: the lowest input delay, MangoHud's own default).
  - **Game** – leave it to the game's own limiter.
  The lock and the target work in every mode, fixed clocks included.
- **CPU cores.** Choose which cores each game may use, core by core on a small map that shows how busy each one is, or with one
  tap: all, only the big ones or only the small ones, taken from what Armada knows about your chip (on the Snapdragon
  8 Elite, which has no small cores: all, the big ones + 2 or only the big ones). Core 0 cannot be switched off by the system, so there
  the game is only kept away from it. Every core comes back when the game closes. The automatic core tests of 0.3 are
  paused since 0.4.0: they have not been tried together with the new CPU control yet.

  <img src="docs/cores.png" alt="CPU cores in the Aparejo panel" width="380">

- **Learning.** Aparejo remembers how much headroom each game needs, so the next session starts with it. The clocks
  themselves are worked out anew all the time.
- **Updates.** Aparejo looks for a new release once a day (this can be turned off) and shows a button that installs
  it through Decky. The download is checked against the SHA-256 published by GitHub.
- **Live status** in the panel: FPS, target, CPU and GPU clocks and GPU load.
- **10 languages** (English, Português, Español, Français, Deutsch, Italiano, Русский, 日本語, 한국어, 中文),
  picked from Steam's language.

## Measured results

All measurements were made on an AYN Odin 3, except the ones under *AYN Odin 2*. How much is saved depends on the device
and the game.

### AYN Odin 2

Metro 2033 at 1280x720 (2026-12-23), whole-device power. Aparejo (CPU + GPU) and no plugin (Armada "Balanced") took turns of a
minute in the same session, six or seven turns each. The first seconds after each switch are left out. A late frame took over
20 % longer than the target frame time.

| Main menu, high quality | | Power | Average FPS | Late frames per minute | 99th-percentile frame time | Change from one frame to the next |
|---|---|---|---|---|---|---|
| 30 FPS target | No plugin | 4.72 W | 30.0 | 231 | 54.1 ms | 8.4 ms |
| | Aparejo | **4.23 W (−10 %)** | 30.0 | **47** | **42.7 ms** | **3.0 ms** |
| 60 FPS target | No plugin | 7.63 W | 59.0 | 273 | 30.4 ms | 3.0 ms |
| | Aparejo | 7.78 W, within the noise | 59.4 | **128** | **25.4 ms** | **2.0 ms** |

At 30 FPS the power was lower in all six pairs of turns. At 60 FPS the frames came more evenly for about the same power, in low
quality too (6.6 W in both, 290 and 192 late frames per minute). The game's own benchmark is too heavy for 60 FPS here, and both ran
the same within the noise: 46.0 FPS at 7.76 W without the plugin, 47.6 FPS at 7.90 W with it.

### 0.4.0 against 0.3.1: steadier frames

![Late frames per minute and frame times, 0.3.1 against 0.4.0](docs/consistency.png)

Both versions took turns in the same session of each game (2026-12-23): about 5 minutes each in Lies of P with the
camera turning, 2 in Far Cry 2, and 8 in Judgment, in the streets and in fights. The first seconds after each switch
are left out. A late frame took over 20 % longer than the target frame time.

| Game | Late frames per minute | 99th-percentile frame time | Change from one frame to the next | Average FPS |
|---|---|---|---|---|
| Lies of P, 30 FPS (Vela FSR 4 on the NPU) | 131 → **7** | 45.4 → **38.7 ms** | 5.0 → **2.2 ms** | 29.94 → 29.96 |
| Far Cry 2, 60 FPS | 348 → **85** | 26.4 → **21.6 ms** | 3.5 → **1.9 ms** | 59.84 in both |
| Judgment, 30 FPS (loading stalls left out) | 5 → 4, within the noise | 35.3 → 35.4 ms | 0.5 ms in both | 29.94 → 29.95 |

An earlier build of the same method brought Control (30 FPS) from 51 to 9 late frames per minute. Far Cry 3 and The
Callisto Protocol ran at the limit of the hardware in the scenes tested, and the two versions were about equal there.

Power is about the same as in 0.3.1: Lies of P drew about 0.3 W more (6.5 → 6.8 W), and in Judgment the difference was
within the noise. The power sensor was not working in the Far Cry 2 session; the clocks there came down from 2212 / 2217
to 1346 / 1088 MHz (small / big cores) and from 998 to 440 MHz (GPU).

### Against no plugin

Measured on 2026-11-18 with an earlier version: whole-device power (USB + battery), 30 FPS target, same scene and save
in each comparison.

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

### Earlier releases

**Against 0.1.6, same session** (2026-11-18)

| Game | Power, 0.1.6 → the version after it | Frame pacing |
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
- **CPU.** Ten times a second Aparejo measures how much work the game's busiest threads really did, with the kernel's
  performance counters. How busy a thread looks says little, because many games spin while they wait for the next
  frame; such a loop goes over the same few bytes of memory, so it can be told apart and left out. The rest gives the
  clock the threads need to be ready in time, and the CPU is locked there (min = max). The smallest cores that can do
  the work get it, and the big ones stay slower, because the same work costs about twice the energy there. In games where
  the CPU and the GPU take turns within a frame, the work goes to the next bigger cores if those are much faster. All of
  this takes 2 to 4 % of one core on the Odin 3, and 5 to 9 % on the Odin 2.
- **Late frames.** Each one is sorted by its cause: the CPU if the game's threads worked through it, the GPU if that was
  busy, neither if the game was loading. After a late frame of the CPU's the clocks stay higher for three seconds, and
  where such frames keep coming the lowest clock allowed rises as well. Both are switched off for a while in games
  where a faster CPU does not help. No automatic can foresee a sudden heavy scene, so a rare late frame is still
  possible; for none at all use fixed clocks.
- **GPU.** The GPU clock is locked too. With a target it is worked out from the cycles the driver counts, which tell how
  much work there is at any clock; otherwise it is the lowest one where the average load stays around 85 %. It goes up
  at once, and each step down is checked against the frames a few seconds later and undone if the game got slower or
  hitched. Aparejo then remembers how busy the GPU may be in this game, which matters where it takes turns with the
  CPU or the NPU.
- **Fallback.** Where the performance counters are not available, or miss much of the work, the CPU goes by the frames
  alone, as in 0.3.1: down one step every few seconds, and up when a frame is late.
- **A target out of reach.** While a game cannot reach the target, Aparejo steps aside: the clocks are left to the system, under
  your ceilings, so the game runs as fast as without the plugin. Aparejo takes over again as soon as the target is held. Only
  where the GPU is clearly what is short does it stay, and gives the CPU just what it needs. When the frame rate stands still
  below the target although neither is busy, it is a limit of the game's own (a film at 30 FPS, for example): Aparejo then
  holds that rate, and saves power there too.
- **Clean exit.** When the game closes, the clocks, Armada's power profile and Steam's limiter settings are put back. The
  same happens, within a second, when the plugin is updated, turned off or removed while a game runs. If it is ever killed
  before it can do that, the CPU clocks are put back the next time it starts.

## Requirements

- A handheld running **Armada OS**, in Steam game mode (gamescope). There is no list of supported models: Aparejo reads
  the core groups, the clocks and the GPU from the device itself, and only uses clocks the system already offers (no
  overclocking).
- Decky Loader 3.x. The plugin runs with root (`"flags": ["root"]`) to read frame times and set clocks. Armada installs a
  native (ARM) Decky since November 2026; with an older x86 one, which runs through an emulator, Aparejo works but the
  performance counters are closed to it, so the CPU goes by the frames alone (see *Fallback* above).

### Tested devices

| Device | Chip | State |
|---|---|---|
| AYN Odin 3 | Snapdragon 8 Elite | Tested. This is where Aparejo is developed. |
| AYN Odin 2 | Snapdragon 8 Gen 2 | Tested since 0.4.1: every control of the panel, clocks, cores, FPS locks, and updating and removing the plugin with a game open. |
| Other handhelds with Armada OS | Snapdragon 865, 8 Gen 3 and others | Not tested yet. 0.4.1 should work better on them than earlier versions: it takes the core groups from Armada's own table for each chip. |

Reports from other devices are welcome, also when everything works.

## Install

1. In Decky's settings, turn on *Developer mode*.
2. In *Developer*, use *Install plugin from URL* with the link of `Aparejo-v0.4.1.zip` from the
   [latest release](../../releases/latest).

Or by hand, from a terminal on the device:

```bash
unzip Aparejo-v0.4.1.zip -d /tmp/aparejo
sudo cp -r /tmp/aparejo/Aparejo ~/homebrew/plugins/
sudo systemctl restart plugin_loader
```

## Use

1. Start a game and open the Aparejo panel in the quick access menu. The game's profile is there already; nothing changes until
   you choose something.
2. Choose the **FPS target**. A heavy game that cannot hold 60 runs more evenly at 30, and saves far more. Set **Automatic** to
   **CPU + GPU** to save the most.
3. Pick how to **lock the FPS**: Steam, MangoHud or the game itself. With MangoHud, also pick its **lock type**
   (*Early* for the smoothest pacing, *Late* for the lowest input delay).
4. Play. Within about half a minute the clocks follow the game; the status box shows them live.

The CPU and GPU sliders below are the **ceilings and floor** the automatic mode works within. Keep the CPU ceilings
at Armada's defaults: when a game falls behind, the clocks go up to them.

## Known limitations

- Steam's frame limiter does not hold some native ARM ports (for example The Last of Us port); use MangoHud there.
- MangoHud works from the next launch of a game after you first change something for it in the panel.
- Under Steam's limiter gamescope reports frame-time spikes that the screen does not show. They are not held against a
  GPU clock there; FPS and the 97th percentile decide.
- Some games pace their frames worse the faster the CPU is (Far Cry 2). Aparejo notices when faster clocks do not help
  and stops raising them for a while, but the frames of such a game stay less even.
- In calm scenes 0.4.0 can draw a little more than 0.3.1, because the clocks stay higher while late frames keep coming.
- Fewer cores do not always use less power: the ones left have to work faster. On the games measured the difference
  was small.
- Tested on an AYN Odin 3 and an AYN Odin 2 only. Reports from other Armada devices are welcome.

## License

MIT
