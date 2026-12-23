package selfheal;

import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;

/**
 * What the reached calls ask (Agent): enter() is called at the start of each; it returns null for a call that runs
 * as written (selfheal's own calls, a call while no test runs, any selfheal error), or the Outcome of the call it
 * checked, healed and ran itself - the call's own body is then skipped and the Outcome is its result.
 */
public final class Hooks {

    /** A call's result: its value, or the error it threw. */
    static final class Outcome {
        final Object value;
        final Throwable error;

        Outcome(Object value, Throwable error) {
            this.value = value;
            this.error = error;
        }
    }

    // selfheal's own calls on the page (and the call it runs) run as written.
    static final ThreadLocal<Boolean> BUSY = ThreadLocal.withInitial(() -> Boolean.FALSE);

    private Hooks() {
    }

    public static Object enter(Object self, Method method, Object[] arguments) {
        if (BUSY.get() || self == null || Run.current() == null) {
            return null;
        }
        try {
            String type = self.getClass().getName();
            if (type.equals(Agent.LOCATOR)) {
                return PlaywrightHooks.step(self, method, arguments);
            }
            if (isWebDriver(self.getClass())) {
                return WebDriverHooks.step(self, method, arguments);
            }
        } catch (Throwable error) {
            Run.warnOnce("hooks:" + error.getClass().getName(), "a call runs as written: " + error);
        }
        return null;
    }

    public static Throwable thrown(Object outcome) {
        return ((Outcome) outcome).error;
    }

    public static Object returned(Object outcome) {
        return ((Outcome) outcome).value;
    }

    private static boolean isWebDriver(Class<?> type) {
        for (Class<?> at = type; at != null; at = at.getSuperclass()) {
            if (at.getName().equals(Agent.WEB_DRIVER)) {
                return true;
            }
        }
        return false;
    }

    /** The method run on the target (the call's own locator or driver, or the healed one), selfheal not asked. */
    static Outcome run(Method method, Object target, Object[] arguments) {
        boolean earlier = BUSY.get();
        BUSY.set(Boolean.TRUE);
        try {
            method.setAccessible(true);
            return new Outcome(method.invoke(target, arguments), null);
        } catch (InvocationTargetException error) {
            return new Outcome(null, error.getCause() != null ? error.getCause() : error);
        } catch (IllegalAccessException | RuntimeException error) {
            return new Outcome(null, error);
        } finally {
            BUSY.set(earlier);
        }
    }

    static String message(Throwable error) {
        String text = String.valueOf(error.getMessage() != null ? error.getMessage() : error);
        return Run.cut(text, 1000);
    }

    /** A note from the engine (healed, or the failure's kind), shown in the test's output. */
    static void note(Object note) {
        if (note != null) {
            System.err.println("[selfheal] " + Run.cut(String.valueOf(note), 500));
        }
    }
}
