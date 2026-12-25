// SPDX-License-Identifier: GPL-3.0-only
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Runtime.CompilerServices;
using System.Runtime.Loader;
using System.Security.Cryptography;
using System.Threading.Tasks;
using Realms;
using osu.Framework.Audio.Track;
using osu.Framework.Platform;
using osu.Framework.Timing;
using osu.Game;
using osu.Game.Beatmaps;
using osu.Game.Beatmaps.Formats;
using osu.Game.IO;
using osu.Game.Online.API;
using osu.Game.Rulesets;
using osu.Game.Rulesets.Catch;
using osu.Game.Rulesets.Mania;
using osu.Game.Rulesets.Osu;
using osu.Game.Rulesets.Taiko;
using osu.Game.Scoring;
using osu.Game.Scoring.Legacy;
using osu.Game.Screens.Play;
using osu.Game.Tests.Visual;

static class Program
{
    static int Main(string[] args)
    {
        bool findOnly = args.Length >= 6 && args[1] == "--find-map";
        bool lookup = !findOnly && args.Length >= 6 && args[3] == "--auto";
        if (!findOnly && !lookup && args.Length != 5)
        {
            Console.Error.WriteLine("Usage:");
            Console.Error.WriteLine("  rescore: engine scratch input.osr (map.osu | --auto) output.osr [md5 data-root ...]");
            Console.Error.WriteLine("  find:    engine --find-map scratch output.osu md5 data-root [...]");
            return 2;
        }

        try
        {
            string engine = Path.GetFullPath(args[0]);
            var resolver = new AssemblyDependencyResolver(Path.Combine(engine, "osu!.dll"));
            AssemblyLoadContext.Default.Resolving += (context, name) =>
            {
                string candidate = resolver.ResolveAssemblyToPath(name) ?? Path.Combine(engine, name.Name + ".dll");
                return File.Exists(candidate) ? context.LoadFromAssemblyPath(candidate) : null;
            };
            AssemblyLoadContext.Default.ResolvingUnmanagedDll += (_, name) =>
            {
                string candidate = resolver.ResolveUnmanagedDllToPath(name)
                    ?? Path.Combine(engine, name.EndsWith(".dll", StringComparison.OrdinalIgnoreCase) ? name : name + ".dll");
                return File.Exists(candidate) ? System.Runtime.InteropServices.NativeLibrary.Load(candidate) : IntPtr.Zero;
            };

            HttpClient.DefaultProxy = new WebProxy("http://127.0.0.1:0");

            if (findOnly)
            {
                string scratch = Path.GetFullPath(args[2]);
                string output = Path.GetFullPath(args[3]);
                string md5 = args[4];
                Directory.CreateDirectory(scratch);
                string found = FindLocalBeatmap(md5, args.Skip(5), scratch, output);
                return found != null ? 0 : 3;
            }

            for (int i = 0; i < 5; i++)
            {
                if (!(lookup && i == 3))
                    args[i] = Path.GetFullPath(args[i]);
            }

            if (lookup)
            {
                string matchedPath = Path.Combine(Path.GetDirectoryName(args[4]), "matched.osu");
                args[3] = FindLocalBeatmap(args[5], args.Skip(6), Path.GetDirectoryName(args[4]), matchedPath);
                if (args[3] == null)
                    return 3;
            }

            foreach (string mode in new[] { "Osu", "Taiko", "Catch", "Mania" })
                AssemblyLoadContext.Default.LoadFromAssemblyPath(Path.Combine(engine, $"osu.Game.Rulesets.{mode}.dll"));

            Directory.CreateDirectory(args[1]);
            Directory.SetCurrentDirectory(args[1]);
            return Run(args);
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error);
            return 1;
        }
    }

    // Open only a disposable copy of the index. The live client keeps all of
    // its state and locks; the only originals we read are the index and map.
    [MethodImpl(MethodImplOptions.NoInlining)]
    static string FindLocalBeatmap(string md5, IEnumerable<string> roots, string scratch, string outputPath)
    {
        if (string.IsNullOrEmpty(md5) || md5.Length != 32 || !md5.All(Uri.IsHexDigit))
            throw new InvalidDataException("Invalid replay beatmap hash.");

        int number = 0;
        foreach (string root in roots)
        {
            string index = Path.Combine(root, "client.realm");
            if (!File.Exists(index))
                continue;

            try
            {
                string snapshot = Path.Combine(scratch, $"library-{number++}.realm");
                using (var source = File.Open(index, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (var copy = File.Open(snapshot, FileMode.CreateNew, FileAccess.Write))
                    source.CopyTo(copy);

                using var realm = Realm.GetInstance(new RealmConfiguration(snapshot)
                {
                    IsDynamic = true,
                    IsReadOnly = true,
                });
                var matches = realm.DynamicApi.All("Beatmap").Filter("MD5Hash ==[c] $0", md5);
                foreach (var map in matches)
                {
                    string hash = map.DynamicApi.Get<string>("Hash");
                    if (hash == null || hash.Length != 64 || !hash.All(Uri.IsHexDigit))
                        continue;
                    string blob = Path.Combine(root, "files", hash.Substring(0, 1), hash.Substring(0, 2), hash);
                    if (!File.Exists(blob))
                        continue;
                    byte[] data = File.ReadAllBytes(blob);
                    if (!Convert.ToHexString(MD5.HashData(data)).Equals(md5, StringComparison.OrdinalIgnoreCase))
                        continue;

                    string parent = Path.GetDirectoryName(outputPath);
                    if (!string.IsNullOrEmpty(parent))
                        Directory.CreateDirectory(parent);
                    File.WriteAllBytes(outputPath, data);
                    return outputPath;
                }
            }
            catch (Exception error)
            {
                Console.Error.WriteLine($"Could not read a local lazer library: {error.Message}");
            }
        }

        return null;
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    static int Run(string[] args)
    {
        using var host = new HeadlessGameHost("osu-rep-convert-lazer", realtime: false);
        var game = new RescoreGame(args[2], args[3], args[4]);
        host.Run(game);
        if (game.Failure != null)
            throw new InvalidOperationException("lazer could not rescore this replay.", game.Failure);
        return game.Exported ? 0 : 1;
    }
}

sealed class RescoreGame : OsuGameBase
{
    readonly string replayPath;
    readonly string mapPath;
    readonly string destination;
    public Exception Failure { get; private set; }
    public bool Exported { get; private set; }
    public override bool UseDevelopmentServer => false;
    protected override int UnhandledExceptionsBeforeCrash => 0;

    public RescoreGame(string replayPath, string mapPath, string destination)
    {
        this.replayPath = replayPath;
        this.mapPath = mapPath;
        this.destination = destination;
        var offline = new DummyAPIAccess();
        offline.SetState(APIState.Offline);
        API = offline;
    }

    protected override Storage CreateStorage(GameHost host, Storage defaultStorage) => defaultStorage;
    protected override void InitialiseFonts() { }

    protected override void LoadComplete()
    {
        base.LoadComplete();
        Add(new RescoreScene(replayPath, mapPath, destination, Finish));
    }

    void Finish(Exception failure)
    {
        Failure = failure;
        Exported = failure == null;
        Host.Exit();
    }
}

sealed class RescoreScene : ScreenTestScene
{
    readonly string replayPath;
    readonly string mapPath;
    readonly string destination;
    readonly Action<Exception> finish;
    ReplayPlayer player;
    Score score;
    bool finished;
    readonly ManualClock simulationClock = new ManualClock { IsRunning = true };
    readonly double step = double.TryParse(Environment.GetEnvironmentVariable("OSU_RESCORE_STEP_MS"),
        System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture,
        out double interval) && interval > 0 ? interval : 2;

    public RescoreScene(string replayPath, string mapPath, string destination, Action<Exception> finish)
    {
        this.replayPath = replayPath;
        this.mapPath = mapPath;
        this.destination = destination;
        this.finish = finish;
    }

    protected override Ruleset CreateRuleset()
    {
        using var original = File.OpenRead(replayPath);
        return ReplayDecoder.CreateRulesetFor(original.ReadByte());
    }

    protected override void LoadComplete()
    {
        base.LoadComplete();
        try
        {
            using var raw = new MemoryStream(File.ReadAllBytes(mapPath));
            using var reader = new LineBufferedReader(raw);
            var parsed = Decoder.GetDecoder<osu.Game.Beatmaps.Beatmap>(reader).Decode(reader);
            parsed.BeatmapInfo.MD5Hash = Convert.ToHexString(MD5.HashData(raw.ToArray())).ToLowerInvariant();
            var map = CreateWorkingBeatmap(parsed);

            using var input = File.OpenRead(replayPath);
            score = new ReplayDecoder(map).Parse(input);
            if (score.Replay.Frames.Count == 0)
                throw new InvalidDataException("The replay has no input frames.");

            Beatmap.Value = map;
            Ruleset.Value = score.ScoreInfo.Ruleset;
            SelectedMods.Value = score.ScoreInfo.Mods;
            player = new RescorePlayer(score, simulationClock, new PlayerConfiguration
            {
                ShowResults = false,
                AllowUserInteraction = false,
                AllowPause = false,
                AllowSkipping = false,
                ShowFailingOverlay = false,
            });
            LoadScreen(player);
        }
        catch (Exception error)
        {
            finished = true;
            finish(error);
        }
    }

    public override bool UpdateSubTree()
    {
        simulationClock.CurrentTime += step;
        return base.UpdateSubTree();
    }

    protected override void Update()
    {
        base.Update();
        if (finished || player == null || !player.IsLoaded)
            return;

        try
        {
            var gameplay = player.GameplayState;
            if (gameplay == null)
                throw new InvalidOperationException("The lazer player could not load the beatmap.");
            if (!gameplay.ScoreProcessor.HasCompleted.Value && !gameplay.HasFailed)
                return;

            gameplay.ScoreProcessor.PopulateScore(score.ScoreInfo);
            gameplay.HealthProcessor.PopulateScore(score.ScoreInfo);
            score.ScoreInfo.TotalScoreVersion = LegacyScoreEncoder.LATEST_VERSION;
            score.ScoreInfo.OnlineID = -1;
            score.ScoreInfo.LegacyOnlineID = -1;
            using (var output = File.Open(destination, FileMode.CreateNew))
                new LegacyScoreEncoder(score, gameplay.Beatmap).Encode(output);

            finished = true;
            finish(null);
        }
        catch (Exception error)
        {
            finished = true;
            finish(error);
        }
    }

    sealed class ReplayDecoder : LegacyScoreDecoder
    {
        readonly WorkingBeatmap map;

        public ReplayDecoder(WorkingBeatmap map) => this.map = map;

        protected override Ruleset GetRuleset(int id) => CreateRulesetFor(id);

        public static Ruleset CreateRulesetFor(int id) => id switch
        {
            0 => new OsuRuleset(),
            1 => new TaikoRuleset(),
            2 => new CatchRuleset(),
            3 => new ManiaRuleset(),
            _ => throw new InvalidDataException($"Unsupported ruleset: {id}."),
        };

        protected override WorkingBeatmap GetBeatmap(string hash)
        {
            if (!string.Equals(hash, map.BeatmapInfo.MD5Hash, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("The selected .osu file is not the exact beatmap version used by this replay.");
            return map;
        }
    }
}

sealed class RescorePlayer : ReplayPlayer
{
    readonly ManualClock simulation;
    public RescorePlayer(Score score, ManualClock simulation, PlayerConfiguration config)
        : base(score, config) => this.simulation = simulation;

    protected override GameplayClockContainer CreateGameplayClockContainer(WorkingBeatmap beatmap, double gameplayStart)
    {
        double start = Math.Min(0, gameplayStart);
        if (beatmap.Storyboard.EarliestEventTime is double storyboardStart)
            start = Math.Min(start, storyboardStart);
        if (beatmap.Beatmap.AudioLeadIn > 0)
            start = Math.Min(start, beatmap.Beatmap.HitObjects.First().StartTime - beatmap.Beatmap.AudioLeadIn);
        return new SteppedGameplayClock(new SteppedTrack(simulation), start, gameplayStart);
    }
}

sealed class SteppedGameplayClock : GameplayClockContainer
{
    readonly SteppedTrack track;

    public SteppedGameplayClock(SteppedTrack track, double start, double gameplayStart)
        : base(track, applyOffsets: false, requireDecoupling: false)
    {
        this.track = track;
        StartTime = start;
        GameplayStartTime = gameplayStart;
        // A virtual track is deterministic: an interpolator backed by a wall
        // stopwatch would sample different times on each run.
        var field = typeof(FramedBeatmapClock).GetField("interpolatedTrack",
            System.Reflection.BindingFlags.Instance | System.Reflection.BindingFlags.NonPublic);
        if (field?.GetValue(GameplayClock) is not InterpolatingFramedClock interpolator)
            throw new NotSupportedException("This lazer build does not expose the expected playback clock.");
        interpolator.AllowableErrorMilliseconds = 0;
        track.BindAdjustments(AdjustmentsFromMods);
    }

    protected override void Dispose(bool isDisposing)
    {
        if (isDisposing)
        {
            track.UnbindAdjustments(AdjustmentsFromMods);
            track.Dispose();
        }
        base.Dispose(isDisposing);
    }
}

sealed class SteppedTrack : Track
{
    readonly ManualClock simulation;
    double previous;
    double position;
    bool running;

    public SteppedTrack(ManualClock simulation) : base("simulation") { this.simulation = simulation; Length = double.PositiveInfinity; }

    public override bool IsRunning => running;
    public override double CurrentTime
    {
        get
        {
            double now = simulation.CurrentTime;
            if (running)
                position += (now - previous) * Rate;
            previous = now;
            return position;
        }
    }

    public override void Start()
    {
        _ = CurrentTime;
        running = true;
    }
    public override Task StartAsync() { Start(); return Task.CompletedTask; }

    public override void Stop()
    {
        _ = CurrentTime;
        running = false;
    }
    public override Task StopAsync() { Stop(); return Task.CompletedTask; }

    public override bool Seek(double seek)
    {
        position = seek;
        previous = simulation.CurrentTime;
        return true;
    }
    public override Task<bool> SeekAsync(double seek) => Task.FromResult(Seek(seek));
}
