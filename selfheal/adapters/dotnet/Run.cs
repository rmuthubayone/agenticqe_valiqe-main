using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;

namespace Selfheal
{
    /// <summary>
    /// The test process's run: the test now running (the NUnit attribute says) and the engine, opened when a test
    /// first acts on a locator. It moves the output folder's earlier run to its history; the report is written when
    /// the run ends.
    ///
    /// The project's folder: SELFHEAL_ROOT, else the folder of the test project's .csproj above the test assembly.
    /// Environment: SELFHEAL_OUTPUT (default selfheal-output there), SELFHEAL_CONFIG (selfheal.json there),
    /// SELFHEAL_MODE, SELFHEAL_ENGINE, SELFHEAL_PYTHON, SELFHEAL_DEBUG=1 (the pipe's messages on stderr; or a file).
    /// </summary>
    internal static class Run
    {
        internal sealed class Test
        {
            internal string Key, Suite, Name, Source;
        }

        private static readonly string[] Skipped = { "System.", "Microsoft.", "NUnit.", "Selfheal.", "HarmonyLib.",
            "MonoMod.", "Castle.", "Xunit.", "<" };
        private static readonly object Lock = new object();
        private static readonly HashSet<string> Warned = new HashSet<string>();
        private static readonly Dictionary<string, string> Sources = new Dictionary<string, string>();
        private static Engine engine;
        private static bool failed;
        private static string root;
        internal static volatile Test Current;

        internal static bool Off =>
            string.Equals(Environment.GetEnvironmentVariable("SELFHEAL_MODE"), "off",
                StringComparison.OrdinalIgnoreCase);

        internal static string Root
        {
            get
            {
                if (root != null) return root;
                var given = Environment.GetEnvironmentVariable("SELFHEAL_ROOT");
                if (!string.IsNullOrEmpty(given)) return root = Path.GetFullPath(given);
                for (var folder = new DirectoryInfo(AppContext.BaseDirectory); folder != null; folder = folder.Parent)
                {
                    if (folder.GetFiles("*.csproj").Length > 0) return root = folder.FullName;
                }
                return root = Directory.GetCurrentDirectory();
            }
        }

        internal static void WarnOnce(string key, string message)
        {
            lock (Warned)
            {
                if (Warned.Add(key)) Console.Error.WriteLine("[selfheal] " + message);
            }
        }

        internal static void Debug(string message)
        {
            var where = Environment.GetEnvironmentVariable("SELFHEAL_DEBUG");
            if (string.IsNullOrEmpty(where)) return;
            var line = $"[selfheal] {Environment.ProcessId} {message}";
            if (where == "1") Console.Error.WriteLine(line);
            else
            {
                try { File.AppendAllText(where, line + Environment.NewLine); } catch (IOException) { /* nowhere */ }
            }
        }

        internal static string Cut(string text, int most) =>
            text == null ? "" : text.Length > most ? text.Substring(0, most) : text;

        // -------------------------------------------------------- tests (the attribute's)

        internal static void StartTest(Test test) => Current = test;

        /// <summary>The test ended: the engine is told its result, when it started it.</summary>
        internal static void EndTest(bool testFailed, string message)
        {
            var ended = Current;
            Current = null;
            if (ended == null || engine == null || engine.StartedTest != ended.Key) return;
            engine.StartedTest = null;
            try
            {
                engine.RequestAsync("end_test", new JsonObject
                {
                    ["failed"] = testFailed, ["message"] = Cut(message ?? "", 2000),
                }).GetAwaiter().GetResult();
            }
            catch (Exception)
            {
                // the engine is gone: nothing to record
            }
        }

        /// <summary>The run ended: the engine closes and writes the run's report.</summary>
        internal static void Close()
        {
            Engine closing;
            lock (Lock)
            {
                closing = engine;
                engine = null;
                failed = true;
            }
            if (closing == null) return;
            try
            {
                closing.RequestAsync("close", new JsonObject { ["write_report"] = true }).GetAwaiter().GetResult();
            }
            catch (Exception)
            {
                // gone
            }
            closing.Close();
        }

        // -------------------------------------------------------- the engine

        /// <summary>The engine, opened the first time; null when it cannot run (said once).</summary>
        internal static async Task<Engine> EngineAsync()
        {
            lock (Lock)
            {
                if (engine != null || failed) return engine;
            }
            Engine opened = null;
            try
            {
                opened = new Engine(PlaywrightHooks.CallAsync, Root);
                var output = Environment.GetEnvironmentVariable("SELFHEAL_OUTPUT") is { Length: > 0 } given
                    ? given : "selfheal-output";
                var result = await opened.RequestAsync("open", new JsonObject
                {
                    ["output_dir"] = Path.GetFullPath(Path.Combine(Root, output)), ["root"] = Root,
                    ["mode"] = Environment.GetEnvironmentVariable("SELFHEAL_MODE"),
                    ["adapter"] = "playwright-dotnet", ["archive"] = true,
                });
                opened.Mode = Json.String(result, "mode");
                if (result?["actions"] is JsonArray actions)
                {
                    foreach (var action in actions) opened.Actions.Add(action.GetValue<string>());
                }
                lock (Lock)
                {
                    engine = opened;
                    if (opened.Mode == "off") failed = true;
                    return failed ? null : engine;
                }
            }
            catch (Exception error)
            {
                lock (Lock) failed = true;
                opened?.Close();
                WarnOnce("engine", $"the engine could not start ({error.Message}): tests run as written. " +
                    "Set SELFHEAL_ENGINE to a packaged engine, or SELFHEAL_PYTHON to the Python with selfheal.");
                return null;
            }
        }

        /// <summary>The test now running started in the engine (the engine numbers its steps from 1).</summary>
        internal static async Task EnsureTestAsync(Engine to, Test test)
        {
            if (to.StartedTest == test.Key) return;
            await to.RequestAsync("start_test", new JsonObject
            {
                ["suite"] = test.Suite, ["test"] = test.Suite + " > " + test.Name, ["source"] = test.Source,
                ["attempt"] = null,
            });
            to.StartedTest = test.Key;
        }

        // -------------------------------------------------------- where a call is in the test code

        /// <summary>The test code's functions (Class.Method, closest first), its first frame's file and line.</summary>
        internal static (List<string> functions, string source, int? line) Where(StackTrace stack)
        {
            var functions = new List<string>();
            string source = null;
            int? line = null;
            foreach (var frame in stack.GetFrames())
            {
                var method = frame.GetMethod();
                var type = method?.DeclaringType;
                if (type == null) continue;
                // An async method's body is its state machine (CartPage+<ClickCheckoutAsync>d__3.MoveNext).
                var name = method.Name;
                if (type.Name.StartsWith("<") && type.DeclaringType != null)
                {
                    var end = type.Name.IndexOf('>');
                    name = end > 1 ? type.Name.Substring(1, end - 1) : name;
                    type = type.DeclaringType;
                }
                var full = type.FullName ?? type.Name;
                if (Skipped.Any(prefix => full.StartsWith(prefix)) || name.StartsWith("<")) continue;
                if (source == null && frame.GetFileName() is { Length: > 0 } file)
                {
                    source = file;
                    line = frame.GetFileLineNumber() > 0 ? frame.GetFileLineNumber() : null;
                }
                functions.Add(type.Name + "." + name);
            }
            return (functions, source, line);
        }

        /// <summary>A test class's source file (ClassName.cs under the project's folder), or null.</summary>
        internal static string SourceOf(string className)
        {
            lock (Sources)
            {
                if (Sources.TryGetValue(className, out var known)) return known;
                string found = null;
                try
                {
                    found = Directory.EnumerateFiles(Root, className + ".cs", SearchOption.AllDirectories)
                        .FirstOrDefault(path => !path.Split(Path.DirectorySeparatorChar)
                            .Any(part => part == "bin" || part == "obj"));
                }
                catch (Exception)
                {
                    found = null;
                }
                return Sources[className] = found;
            }
        }

        /// <summary>A test class's suite name: its source file from the project's folder, else its full name.</summary>
        internal static string SuiteOf(string fullName, string className)
        {
            var source = SourceOf(className);
            return source != null ? Path.GetRelativePath(Root, source).Replace('\\', '/') : fullName;
        }
    }
}
