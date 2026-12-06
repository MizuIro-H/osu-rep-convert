# osu-rep-convert

Windows GUI source for converting local osu!standard replays between Stable and Lazer.

- Stable to Lazer uses the installed Lazer engine, without adding Classic, and preserves the original play timestamp.
- Lazer to Stable uses a modified danser-go backend for offline ScoreV1 or ScoreV2 scoring. Compatible mods can use optional No Fail. ScoreV1 export rejects 32-bit overflow.
- The original replay is not overwritten. The two clients can judge the same inputs differently.

See [BUILD.txt](BUILD.txt) for the original Windows build notes. This source-only checkout excludes compiled helpers, Python/Tk, BASS/MinGW runtime binaries and offline Go module archives. Supply those build inputs separately. The Go dependency versions are pinned in danser-go/go.mod. Forward conversion needs a local osu!lazer installation and .NET 10; reverse conversion uses the beatmap roots in runtime/sv2_core.py.

Project additions are GPL-3.0-only. See [LICENSE](LICENSE), [danser-go credits](danser-go/CREDITS.md) and the [third-party notices](runtime/licenses/).
