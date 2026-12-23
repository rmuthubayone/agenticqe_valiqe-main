package selfheal;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.microsoft.playwright.Frame;
import com.microsoft.playwright.Locator;
import com.microsoft.playwright.Page;
import com.microsoft.playwright.options.LoadState;
import com.microsoft.playwright.options.WaitForSelectorState;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Playwright for Java: a Locator's action (click, fill, ... - config playwright.actions) and the assertion behind
 * assertThat(locator) (LocatorImpl.expect), checked and healed before they run, as register.js does for TypeScript.
 * A healed call runs on page.locator(the selector found); one with nothing to heal fails fast. A locator inside a
 * frame (not a frameLocator's), or any selfheal error: the call runs as written.
 *
 * Playwright's internals used, each read here only and guarded (one a version lacks is said once and what needs it
 * runs as written): LocatorImpl's selector and frame, PageImpl's timeoutSettings, FrameExpectOptions' timeout and
 * isNot, FrameExpectResult's matches and log.
 */
final class PlaywrightHooks {
    private static final Map<Integer, Page> PAGES = new LinkedHashMap<>();
    private static final Map<Page, Integer> IDS = new IdentityHashMap<>();
    private static final Map<Page, List<String>> ERRORS = new IdentityHashMap<>();
    static final Engine.Pages CALLS = PlaywrightHooks::call;

    private PlaywrightHooks() {
    }

    /** The call checked, healed and run (Hooks.Outcome), or null: run it as written. */
    static Object step(Object self, Method method, Object[] arguments) {
        Run.Test test = Run.current();
        String selector = Internals.selector(self);
        if (test == null || selector == null) {
            return null;
        }
        Locator locator = (Locator) self;
        Page page = locator.page();
        if (!Internals.inMainFrame(self, page)) {
            return null;
        }
        String name = method.getName();
        boolean expect = name.equals("expect");
        Engine engine = Run.engine(Run.PLAYWRIGHT, CALLS);
        if (engine == null || !engine.actions.contains(name)) {
            return null;
        }
        Object options = optionsOf(method, arguments);
        Double timeout = Internals.timeoutOf(options);
        Map<String, Object> call = Json.object("page", idOf(page), "method", name, "selector", selector,
                "state", name.equals("waitFor") ? Internals.state(options) : null,
                "assertion", expect ? arguments[0] : null, "negated", expect && Internals.isNot(options),
                "timeout_s", (timeout != null ? timeout : Internals.pageTimeoutMs(page)) / 1000.0);
        call.putAll(Run.where(new Throwable().getStackTrace()));
        JsonObject decided;
        boolean earlier = Hooks.BUSY.get();
        Hooks.BUSY.set(Boolean.TRUE);
        try {
            Run.ensureTest(engine, test);
            decided = engine.request("before", call).getAsJsonObject();
        } catch (Exception error) {
            Run.warnOnce("before", error.getMessage() + ": steps run as written");
            return null;
        } finally {
            Hooks.BUSY.set(earlier);
        }
        Hooks.note(Json.string(decided, "note"));
        String used = Json.string(decided, "used");
        Object target = used == null || used.equals(selector) ? self : page.locator(used);
        JsonElement failFast = decided.get("fail_fast_ms");
        Object[] run = arguments;
        if (failFast != null && !failFast.isJsonNull()) {
            run = Internals.withTimeout(method, arguments, failFast.getAsDouble());
        }
        Hooks.Outcome outcome = Hooks.run(method, target, run);
        if (options != null && run != arguments) {
            Internals.setTimeout(options, timeout);         // the test's own options as they were
        }
        JsonElement token = decided.get("token");
        if (token != null && !token.isJsonNull()) {
            boolean passed = outcome.error == null && (!expect || Internals.matched(outcome.value, options));
            String message = outcome.error != null ? Hooks.message(outcome.error)
                    : passed ? "" : Internals.log(outcome.value, (String) arguments[0]);
            Hooks.BUSY.set(Boolean.TRUE);
            try {
                JsonElement after = engine.request("after", Json.object("token", token.getAsInt(), "passed", passed,
                        "message", message));
                if (after != null && after.isJsonObject()) {
                    Hooks.note(Json.string(after.getAsJsonObject(), "note"));
                }
            } catch (Exception error) {
                // the engine is gone: nothing to record
            } finally {
                Hooks.BUSY.set(earlier);
            }
        }
        return outcome;
    }

    /** The argument holding the call's options (the last whose class has a timeout), or null. */
    private static Object optionsOf(Method method, Object[] arguments) {
        Class<?>[] types = method.getParameterTypes();
        for (int i = types.length - 1; i >= 0; i--) {
            if (Internals.timeoutField(types[i]) != null) {
                return arguments[i];
            }
        }
        return null;
    }

    // -------------------------------------------------------- the page, as the engine asks it

    private static synchronized int idOf(Page page) {
        Integer known = IDS.get(page);
        if (known != null) {
            return known;
        }
        int id = PAGES.size() + 1;
        PAGES.put(id, page);
        IDS.put(page, id);
        List<String> kept = Collections.synchronizedList(new ArrayList<>());
        ERRORS.put(page, kept);
        try {
            page.onPageError(error -> keep(kept, error));
            page.onConsoleMessage(message -> {
                if ("error".equals(message.type())) {
                    keep(kept, "console: " + message.text());
                }
            });
        } catch (RuntimeException error) {
            // a page that cannot be watched: no facts from it
        }
        return id;
    }

    private static void keep(List<String> kept, String text) {
        kept.add(Run.cut(String.valueOf(text).replaceAll("\\s+", " "), 300));
        while (kept.size() > 20) {
            kept.remove(0);
        }
    }

    static Object call(int id, String op, JsonObject params) {
        Page page = PAGES.get(id);
        if (page == null || page.isClosed()) {
            throw new IllegalStateException("the page is closed");
        }
        String selector = Json.string(params, "selector");
        switch (op) {
            case "count":
                return page.locator(selector).count();
            case "wait":
                try {
                    page.locator(selector).first().waitFor(new Locator.WaitForOptions()
                            .setState(WaitForSelectorState.ATTACHED).setTimeout(params.get("ms").getAsDouble()));
                    return true;
                } catch (RuntimeException error) {
                    return false;
                }
            case "evaluate":
                Object argument = Json.plain(params.get("arg"));
                if (selector != null) {
                    return page.locator(selector).first().evaluate(Json.string(params, "script"), argument);
                }
                return page.evaluate(Json.string(params, "script"), argument);
            case "screenshot":
                page.screenshot(new Page.ScreenshotOptions().setPath(Paths.get(Json.string(params, "path"))));
                return true;
            case "settle":
                try {
                    page.waitForLoadState(LoadState.LOAD,
                            new Page.WaitForLoadStateOptions().setTimeout(params.get("ms").getAsDouble()));
                    return true;
                } catch (RuntimeException error) {
                    return false;
                }
            case "act":
                return act(page, params.getAsJsonObject("step"));
            case "errors":
                return new ArrayList<>(ERRORS.getOrDefault(page, Collections.emptyList()));
            case "pages":
                return page.context().pages().size();
            case "in_frame":
                List<Frame> frames = page.frames();
                for (Frame frame : frames.subList(Math.min(1, frames.size()), Math.min(11, frames.size()))) {
                    try {
                        if (frame.locator(selector).count() > 0) {
                            return !frame.name().isEmpty() ? frame.name() : !frame.url().isEmpty() ? frame.url()
                                    : "an iframe";
                        }
                    } catch (RuntimeException error) {
                        // a frame that went away
                    }
                }
                return null;
            default:
                throw new IllegalArgumentException("no page call " + op);
        }
    }

    /** A step a person showed or described, done: true, or why not. */
    private static Object act(Page page, JsonObject step) {
        String action = Json.string(step, "action");
        String value = Json.string(step, "value");
        Locator target = page.locator(Json.string(step, "selector"));
        try {
            switch (String.valueOf(action)) {
                case "click": target.click(); break;
                case "fill": target.fill(value == null ? "" : value); break;
                case "select": target.selectOption(value == null ? "" : value); break;
                case "press": {
                    String key = Json.string(step, "key");
                    target.press(key != null ? key : "Enter");
                    break;
                }
                case "check": target.check(); break;
                case "uncheck": target.uncheck(); break;
                case "hover": target.hover(); break;
                default: return "no action " + action;
            }
            return true;
        } catch (RuntimeException error) {
            return Run.cut(String.valueOf(error.getMessage()), 400);
        }
    }

    // ============================================================
    // Playwright's internals - each read here only, each guarded
    // ============================================================

    static final class Internals {
        private Internals() {
        }

        static Object field(Object owner, String name) throws ReflectiveOperationException {
            for (Class<?> type = owner.getClass(); type != null; type = type.getSuperclass()) {
                try {
                    Field found = type.getDeclaredField(name);
                    found.setAccessible(true);
                    return found.get(owner);
                } catch (NoSuchFieldException error) {
                    // its superclass's
                }
            }
            throw new NoSuchFieldException(name);
        }

        static String selector(Object locator) {
            try {
                Object found = field(locator, "selector");
                if (found instanceof String) {
                    return (String) found;
                }
            } catch (ReflectiveOperationException | RuntimeException error) {
                missing("LocatorImpl.selector", "locator calls run as written: nothing is healed");
            }
            return null;
        }

        static boolean inMainFrame(Object locator, Page page) {
            try {
                return field(locator, "frame") == page.mainFrame();
            } catch (ReflectiveOperationException | RuntimeException error) {
                missing("LocatorImpl.frame", "a locator's frame is taken as the page's");
                return true;
            }
        }

        /** The page's timeout for an action (setDefaultTimeout, else 30 s), in milliseconds. */
        static double pageTimeoutMs(Page page) {
            try {
                Object settings = field(page, "timeoutSettings");
                Method timeout = settings.getClass().getDeclaredMethod("timeout", Double.class);
                timeout.setAccessible(true);
                return ((Number) timeout.invoke(settings, (Object) null)).doubleValue();
            } catch (ReflectiveOperationException | RuntimeException error) {
                missing("PageImpl.timeoutSettings", "the step's wait is 30 seconds");
                return 30000;
            }
        }

        static Field timeoutField(Class<?> type) {
            try {
                Field found = type.getDeclaredField("timeout");
                return found.getType() == Double.class ? found : null;
            } catch (NoSuchFieldException | RuntimeException error) {
                return null;
            }
        }

        static Double timeoutOf(Object options) {
            if (options == null) {
                return null;
            }
            try {
                Field found = timeoutField(options.getClass());
                if (found == null) {
                    return null;
                }
                found.setAccessible(true);
                return (Double) found.get(options);
            } catch (ReflectiveOperationException | RuntimeException error) {
                return null;
            }
        }

        static void setTimeout(Object options, Double timeout) {
            try {
                Field found = timeoutField(options.getClass());
                found.setAccessible(true);
                found.set(options, timeout);
            } catch (ReflectiveOperationException | RuntimeException error) {
                // left as it is
            }
        }

        /** The arguments with the options' timeout set (options made when the call has none). */
        static Object[] withTimeout(Method method, Object[] arguments, double ms) {
            Object[] copy = arguments.clone();
            Class<?>[] types = method.getParameterTypes();
            for (int i = types.length - 1; i >= 0; i--) {
                if (timeoutField(types[i]) != null) {
                    try {
                        if (copy[i] == null) {
                            java.lang.reflect.Constructor<?> made = types[i].getDeclaredConstructor();
                            made.setAccessible(true);
                            copy[i] = made.newInstance();
                        }
                        setTimeout(copy[i], ms);
                    } catch (ReflectiveOperationException | RuntimeException error) {
                        return arguments;
                    }
                    return copy;
                }
            }
            return arguments;
        }

        static String state(Object options) {
            try {
                Object found = options == null ? null : field(options, "state");
                return found == null ? null : found.toString().toLowerCase();
            } catch (ReflectiveOperationException | RuntimeException error) {
                return null;
            }
        }

        static boolean isNot(Object options) {
            try {
                return options != null && Boolean.TRUE.equals(field(options, "isNot"));
            } catch (ReflectiveOperationException | RuntimeException error) {
                missing("FrameExpectOptions.isNot", "an assertion is taken as not negated");
                return false;
            }
        }

        /** An assertion's result held (matches is not isNot); one that cannot be read: held. */
        static boolean matched(Object result, Object options) {
            try {
                return result == null || Boolean.TRUE.equals(field(result, "matches")) != isNot(options);
            } catch (ReflectiveOperationException | RuntimeException error) {
                missing("FrameExpectResult.matches", "an assertion's result is taken as held");
                return true;
            }
        }

        static String log(Object result, String expression) {
            try {
                Object found = result == null ? null : field(result, "log");
                if (found instanceof List && !((List<?>) found).isEmpty()) {
                    return Run.cut(String.join(" ", ((List<?>) found).stream().map(String::valueOf)
                            .toArray(String[]::new)), 1000);
                }
            } catch (ReflectiveOperationException | RuntimeException error) {
                // no log
            }
            return "expect " + expression + " did not hold";
        }

        static void missing(String name, String effect) {
            Run.warnOnce("internal:" + name, "this Playwright for Java has no " + name + ": " + effect);
        }
    }
}
