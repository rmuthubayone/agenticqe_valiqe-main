using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Reflection;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using HarmonyLib;
using Microsoft.Playwright;

namespace Selfheal
{
    /// <summary>
    /// Playwright for .NET: a Locator's action (ClickAsync, FillAsync, ... - config playwright.actions, named as in
    /// TypeScript: click, fill) and the assertion behind Expect(locator) (Locator.ExpectAsync), checked and healed
    /// before they run, as register.js does for TypeScript. The calls are reached with Harmony (a prefix on
    /// Microsoft.Playwright.Core.Locator's methods): a healed call runs on Page.Locator(the selector found); one with
    /// nothing to heal fails fast. A locator inside a frame (not a FrameLocator's), a call while no test runs, or
    /// any selfheal error: the call runs as written.
    ///
    /// Playwright's internals used, each read here only and guarded (one a version lacks is said once and what
    /// needs it runs as written): Locator's _selector and _frame, Page's _timeoutSettings, FrameExpectOptions'
    /// Timeout and IsNot, FrameExpectResult's Matches and Log.
    /// </summary>
    internal static class PlaywrightHooks
    {
        private static readonly string[] ActionNames = { "ClickAsync", "DblClickAsync", "TapAsync", "HoverAsync",
            "FocusAsync", "CheckAsync", "UncheckAsync", "SetCheckedAsync", "FillAsync", "ClearAsync", "TypeAsync",
            "PressSequentiallyAsync", "PressAsync", "SelectOptionAsync", "SelectTextAsync", "SetInputFilesAsync",
            "TextContentAsync", "InnerTextAsync", "InnerHTMLAsync", "InputValueAsync", "GetAttributeAsync",
            "IsCheckedAsync", "ScrollIntoViewIfNeededAsync", "DragToAsync", "WaitForAsync", "ExpectAsync" };
        // selfheal's own calls on the page (and the call it runs) run as written: this flow's.
        private static readonly AsyncLocal<bool> Busy = new AsyncLocal<bool>();
        private static readonly Dictionary<int, IPage> Pages = new Dictionary<int, IPage>();
        private static readonly Dictionary<IPage, List<string>> Errors = new Dictionary<IPage, List<string>>();
        private static bool installed;

        /// <summary>The engine's name for a method: ClickAsync is click, DblClickAsync dblclick.</summary>
        internal static string EngineName(string method)
        {
            var name = method.EndsWith("Async") ? method.Substring(0, method.Length - 5) : method;
            if (name == "DblClick") return "dblclick";
            return char.ToLowerInvariant(name[0]) + name.Substring(1);
        }

        /// <summary>The prefixes put on Locator's methods (once); false when they cannot be.</summary>
        internal static bool Install()
        {
            lock (Pages)
            {
                if (installed) return true;
                installed = true;
            }
            try
            {
                var locator = typeof(IPage).Assembly.GetType("Microsoft.Playwright.Core.Locator", true);
                var harmony = new Harmony("selfheal.playwright");
                var flags = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic |
                            BindingFlags.DeclaredOnly;
                foreach (var method in locator.GetMethods(flags).Where(m => ActionNames.Contains(m.Name)))
                {
                    MethodInfo prefix;
                    if (method.ReturnType == typeof(Task))
                        prefix = typeof(Prefixes).GetMethod(nameof(Prefixes.Task));
                    else if (method.ReturnType.IsGenericType &&
                             method.ReturnType.GetGenericTypeDefinition() == typeof(Task<>))
                        prefix = typeof(Prefixes<>).MakeGenericType(method.ReturnType.GetGenericArguments()[0])
                            .GetMethod("Task");
                    else continue;
                    harmony.Patch(method, prefix: new HarmonyMethod(prefix));
                }
                AppDomain.CurrentDomain.ProcessExit += (_, _) => Run.Close();     // a run that did not end its suite
                Run.Debug("Playwright's Locator reached");
                return true;
            }
            catch (Exception error)
            {
                Run.WarnOnce("install",
                    $"Playwright's Locator cannot be reached ({error.Message}): tests run as written");
                return false;
            }
        }

        /// <summary>True when selfheal takes this call (a test runs, not selfheal's own call).</summary>
        internal static bool Takes(object locator) => !Busy.Value && Run.Current != null && locator != null;

        internal static async Task<object> StepAsync(object self, MethodInfo method, object[] arguments)
        {
            Busy.Value = true;              // this flow only: the caller's is as it was
            var stack = new StackTrace(true);
            var test = Run.Current;
            var selector = Internals.Selector(self);
            var locator = (ILocator)self;
            IPage page = null;
            try
            {
                page = locator.Page;
            }
            catch (Exception)
            {
                // no page
            }
            var name = EngineName(method.Name);
            Engine engine = test != null && selector != null && page != null && Internals.InMainFrame(self, page)
                ? await Run.EngineAsync() : null;
            if (engine == null || !engine.Actions.Contains(name))
                return await RunAsync(method, self, arguments);
            bool expect = name == "expect";
            var at = OptionsAt(method);
            var options = at >= 0 ? arguments[at] : null;
            float? timeout = Internals.Timeout(options);
            var (functions, source, line) = Run.Where(stack);
            var call = new JsonObject
            {
                ["page"] = IdOf(page), ["method"] = name, ["selector"] = selector,
                ["state"] = name == "waitFor" ? Internals.State(options) : null,
                ["assertion"] = expect ? (string)arguments[0] : null,
                ["negated"] = expect && Internals.IsNot(options),
                ["timeout_s"] = (timeout ?? Internals.PageTimeoutMs(page)) / 1000.0,
                ["functions"] = new JsonArray(functions.Select(f => (JsonNode)f).ToArray()),
                ["source"] = source, ["line"] = line,
            };
            JsonNode decided;
            try
            {
                await Run.EnsureTestAsync(engine, test);
                decided = await engine.RequestAsync("before", call);
            }
            catch (Exception error)
            {
                Run.WarnOnce("before", error.Message + ": steps run as written");
                return await RunAsync(method, self, arguments);
            }
            Note(Json.String(decided, "note"));
            var used = Json.String(decided, "used");
            object target = used == null || used == selector ? self : page.Locator(used);
            var run = arguments;
            if (decided["fail_fast_ms"] is JsonValue failFast && at >= 0)
            {
                run = (object[])arguments.Clone();
                run[at] = Internals.WithTimeout(method.GetParameters()[at].ParameterType, options,
                    (float)failFast.GetValue<double>());
            }
            object value = null;
            Exception thrown = null;
            try
            {
                value = await RunAsync(method, target, run);
            }
            catch (Exception error)
            {
                thrown = error;
            }
            finally
            {
                if (run != arguments && options != null) Internals.SetTimeout(options, timeout);
            }
            if (decided["token"] is JsonValue token)
            {
                bool passed = thrown == null && (!expect || Internals.Matched(value, options));
                var message = thrown != null ? Run.Cut(thrown.Message, 1000)
                    : passed ? "" : Internals.Log(value, (string)arguments[0]);
                try
                {
                    var after = await engine.RequestAsync("after", new JsonObject
                    {
                        ["token"] = token.GetValue<int>(), ["passed"] = passed, ["message"] = message,
                    });
                    Note(Json.String(after, "note"));
                }
                catch (Exception)
                {
                    // the engine is gone: nothing to record
                }
            }
            if (thrown != null) System.Runtime.ExceptionServices.ExceptionDispatchInfo.Capture(thrown).Throw();
            return value;
        }

        /// <summary>The method run on the target (its own locator, or the healed one); its awaited result.</summary>
        private static async Task<object> RunAsync(MethodInfo method, object target, object[] arguments)
        {
            Busy.Value = true;
            Task task;
            try
            {
                task = (Task)method.Invoke(target, arguments);
            }
            catch (TargetInvocationException error) when (error.InnerException != null)
            {
                System.Runtime.ExceptionServices.ExceptionDispatchInfo.Capture(error.InnerException).Throw();
                throw;
            }
            await task;
            return task.GetType().IsGenericType ? task.GetType().GetProperty("Result")?.GetValue(task) : null;
        }

        private static int OptionsAt(MethodInfo method)
        {
            var parameters = method.GetParameters();
            for (int i = parameters.Length - 1; i >= 0; i--)
            {
                if (Internals.TimeoutProperty(parameters[i].ParameterType) != null) return i;
            }
            return -1;
        }

        private static void Note(string note)
        {
            if (!string.IsNullOrEmpty(note)) Console.Error.WriteLine("[selfheal] " + Run.Cut(note, 500));
        }

        // -------------------------------------------------------- the page, as the engine asks it

        private static int IdOf(IPage page)
        {
            lock (Pages)
            {
                foreach (var pair in Pages)
                {
                    if (ReferenceEquals(pair.Value, page)) return pair.Key;
                }
                int id = Pages.Count + 1;
                Pages[id] = page;
                var kept = new List<string>();
                Errors[page] = kept;
                void Keep(string text)
                {
                    lock (kept)
                    {
                        kept.Add(Run.Cut(System.Text.RegularExpressions.Regex.Replace(text ?? "", @"\s+", " "), 300));
                        if (kept.Count > 20) kept.RemoveAt(0);
                    }
                }
                try
                {
                    page.PageError += (_, error) => Keep(error);
                    page.Console += (_, message) =>
                    {
                        if (message.Type == "error") Keep("console: " + message.Text);
                    };
                }
                catch (Exception)
                {
                    // a page that cannot be watched: no facts from it
                }
                return id;
            }
        }

        internal static async Task<object> CallAsync(int id, string op, JsonObject parameters)
        {
            IPage page;
            lock (Pages) Pages.TryGetValue(id, out page);
            if (page == null || page.IsClosed) throw new InvalidOperationException("the page is closed");
            var selector = Json.String(parameters, "selector");
            switch (op)
            {
                case "count":
                    return await page.Locator(selector).CountAsync();
                case "wait":
                    try
                    {
                        await page.Locator(selector).First.WaitForAsync(new LocatorWaitForOptions
                        {
                            State = WaitForSelectorState.Attached, Timeout = (float)parameters["ms"].GetValue<double>(),
                        });
                        return true;
                    }
                    catch (Exception)
                    {
                        return false;
                    }
                case "evaluate":
                    var argument = Json.Plain(parameters["arg"]);
                    var script = Json.String(parameters, "script");
                    if (selector != null) return await page.Locator(selector).First.EvaluateAsync(script, argument);
                    return await page.EvaluateAsync(script, argument);
                case "screenshot":
                    await page.ScreenshotAsync(new PageScreenshotOptions { Path = Json.String(parameters, "path") });
                    return true;
                case "settle":
                    try
                    {
                        await page.WaitForLoadStateAsync(LoadState.Load, new PageWaitForLoadStateOptions
                        {
                            Timeout = (float)parameters["ms"].GetValue<double>(),
                        });
                        return true;
                    }
                    catch (Exception)
                    {
                        return false;
                    }
                case "act":
                    return await ActAsync(page, parameters["step"] as JsonObject);
                case "errors":
                    lock (Pages)
                    {
                        return Errors.TryGetValue(page, out var kept) ? kept.ToList() : new List<string>();
                    }
                case "pages":
                    return page.Context.Pages.Count;
                case "in_frame":
                    foreach (var frame in page.Frames.Skip(1).Take(10))
                    {
                        try
                        {
                            if (await frame.Locator(selector).CountAsync() > 0)
                                return frame.Name is { Length: > 0 } ? frame.Name
                                    : frame.Url is { Length: > 0 } ? frame.Url : "an iframe";
                        }
                        catch (Exception)
                        {
                            // a frame that went away
                        }
                    }
                    return null;
                default:
                    throw new ArgumentException("no page call " + op);
            }
        }

        /// <summary>A step a person showed or described, done: true, or why not.</summary>
        private static async Task<object> ActAsync(IPage page, JsonObject step)
        {
            var action = Json.String(step, "action");
            var value = Json.String(step, "value") ?? "";
            var target = page.Locator(Json.String(step, "selector"));
            try
            {
                switch (action)
                {
                    case "click": await target.ClickAsync(); break;
                    case "fill": await target.FillAsync(value); break;
                    case "select": await target.SelectOptionAsync(value); break;
                    case "press": await target.PressAsync(Json.String(step, "key") ?? "Enter"); break;
                    case "check": await target.CheckAsync(); break;
                    case "uncheck": await target.UncheckAsync(); break;
                    case "hover": await target.HoverAsync(); break;
                    default: return "no action " + action;
                }
                return true;
            }
            catch (Exception error)
            {
                return Run.Cut(error.Message, 400);
            }
        }

        // ============================================================
        // Playwright's internals - each read here only, each guarded
        // ============================================================

        private static class Internals
        {
            private const BindingFlags Any = BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic;

            private static object Field(object owner, string name)
            {
                for (var type = owner.GetType(); type != null; type = type.BaseType)
                {
                    var found = type.GetField(name, Any | BindingFlags.DeclaredOnly);
                    if (found != null) return found.GetValue(owner);
                }
                throw new MissingFieldException(owner.GetType().Name, name);
            }

            private static object Property(object owner, string name) =>
                (owner.GetType().GetProperty(name, Any) ?? throw new MissingMemberException(owner.GetType().Name, name))
                .GetValue(owner);

            internal static string Selector(object locator)
            {
                try
                {
                    return Field(locator, "_selector") as string;
                }
                catch (Exception)
                {
                    Missing("Locator._selector", "locator calls run as written: nothing is healed");
                    return null;
                }
            }

            internal static bool InMainFrame(object locator, IPage page)
            {
                try
                {
                    return ReferenceEquals(Field(locator, "_frame"), page.MainFrame);
                }
                catch (Exception)
                {
                    Missing("Locator._frame", "a locator's frame is taken as the page's");
                    return true;
                }
            }

            /// <summary>The page's timeout for an action (SetDefaultTimeout, else 30 s), in milliseconds.</summary>
            internal static float PageTimeoutMs(IPage page)
            {
                try
                {
                    var settings = Field(page, "_timeoutSettings");
                    var timeout = settings.GetType().GetMethod("Timeout", Any);
                    return (float)timeout!.Invoke(settings, new object[] { null })!;
                }
                catch (Exception)
                {
                    Missing("Page._timeoutSettings", "the step's wait is 30 seconds");
                    return 30000;
                }
            }

            internal static PropertyInfo TimeoutProperty(Type type)
            {
                var found = type.GetProperty("Timeout", Any);
                return found != null && found.PropertyType == typeof(float?) && found.CanWrite ? found : null;
            }

            internal static float? Timeout(object options) =>
                options == null ? null : (float?)TimeoutProperty(options.GetType())?.GetValue(options);

            internal static void SetTimeout(object options, float? timeout)
            {
                try
                {
                    TimeoutProperty(options.GetType())?.SetValue(options, timeout);
                }
                catch (Exception)
                {
                    // left as it is
                }
            }

            /// <summary>The options with their timeout set (made when the call has none).</summary>
            internal static object WithTimeout(Type type, object options, float ms)
            {
                options ??= Activator.CreateInstance(type, true);
                SetTimeout(options, ms);
                return options;
            }

            internal static string State(object options)
            {
                try
                {
                    return options == null ? null : Property(options, "State")?.ToString()?.ToLowerInvariant();
                }
                catch (Exception)
                {
                    return null;
                }
            }

            internal static bool IsNot(object options)
            {
                try
                {
                    return options != null && Property(options, "IsNot") is true;
                }
                catch (Exception)
                {
                    Missing("FrameExpectOptions.IsNot", "an assertion is taken as not negated");
                    return false;
                }
            }

            /// <summary>An assertion's result held (Matches is not IsNot); one that cannot be read: held.</summary>
            internal static bool Matched(object result, object options)
            {
                try
                {
                    return result == null || (Property(result, "Matches") is true) != IsNot(options);
                }
                catch (Exception)
                {
                    Missing("FrameExpectResult.Matches", "an assertion's result is taken as held");
                    return true;
                }
            }

            internal static string Log(object result, string expression)
            {
                try
                {
                    if (result != null && Property(result, "Log") is string[] { Length: > 0 } log)
                        return Run.Cut(string.Join(" ", log), 1000);
                }
                catch (Exception)
                {
                    // no log
                }
                return $"expect {expression} did not hold";
            }

            private static void Missing(string name, string effect) =>
                Run.WarnOnce("internal:" + name, $"this Playwright for .NET has no {name}: {effect}");
        }
    }

    /// <summary>The prefix on a Locator method that returns a Task: selfheal's step, or the call as written.</summary>
    public static class Prefixes
    {
        public static bool Task(object __instance, MethodBase __originalMethod, object[] __args, ref Task __result)
        {
            if (!PlaywrightHooks.Takes(__instance)) return true;
            __result = PlaywrightHooks.StepAsync(__instance, (MethodInfo)__originalMethod, __args);
            return false;
        }
    }

    /// <summary>The prefix on a Locator method that returns a Task of T.</summary>
    public static class Prefixes<T>
    {
        public static bool Task(object __instance, MethodBase __originalMethod, object[] __args, ref Task<T> __result)
        {
            if (!PlaywrightHooks.Takes(__instance)) return true;
            __result = Typed(__instance, (MethodInfo)__originalMethod, __args);
            return false;
        }

        private static async Task<T> Typed(object self, MethodInfo method, object[] arguments) =>
            (T)await PlaywrightHooks.StepAsync(self, method, arguments);
    }
}
