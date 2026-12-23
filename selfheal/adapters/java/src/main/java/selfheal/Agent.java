package selfheal;

import net.bytebuddy.agent.ByteBuddyAgent;
import net.bytebuddy.agent.builder.AgentBuilder;
import net.bytebuddy.asm.Advice;
import net.bytebuddy.implementation.bytecode.assign.Assigner;

import java.lang.instrument.Instrumentation;
import java.lang.reflect.Method;

import static net.bytebuddy.matcher.ElementMatchers.isMethod;
import static net.bytebuddy.matcher.ElementMatchers.isStatic;
import static net.bytebuddy.matcher.ElementMatchers.nameStartsWith;
import static net.bytebuddy.matcher.ElementMatchers.named;
import static net.bytebuddy.matcher.ElementMatchers.namedOneOf;
import static net.bytebuddy.matcher.ElementMatchers.not;
import static net.bytebuddy.matcher.ElementMatchers.returns;
import static net.bytebuddy.matcher.ElementMatchers.takesArguments;

/**
 * How selfheal reaches the calls with no change to the tests: Playwright's LocatorImpl (its actions, and expect -
 * what assertThat(locator) calls) and Selenium's RemoteWebDriver.findElement get a few lines at their start and end
 * (Byte Buddy's Advice: Hooks decides; a call it does not take runs as written). Installed by the JUnit listener when
 * the run starts (the JVM's attach; Java 21 says once that an agent was loaded), or from the start with
 * -javaagent:selfheal-java.jar.
 */
public final class Agent {
    static final String LOCATOR = "com.microsoft.playwright.impl.LocatorImpl";
    static final String WEB_DRIVER = "org.openqa.selenium.remote.RemoteWebDriver";
    // Locator's methods checked before they run (config playwright.actions; the engine says which it checks).
    static final String[] ACTIONS = {"click", "dblclick", "tap", "hover", "focus", "check", "uncheck", "setChecked",
        "fill", "clear", "type", "pressSequentially", "press", "selectOption", "selectText", "setInputFiles",
        "textContent", "innerText", "innerHTML", "inputValue", "getAttribute", "isChecked", "scrollIntoViewIfNeeded",
        "dragTo", "waitFor", "expect"};

    private static volatile Instrumentation instrumentation;
    private static boolean installed;

    private Agent() {
    }

    public static void premain(String arguments, Instrumentation given) {
        instrumentation = given;
        install();
    }

    public static void agentmain(String arguments, Instrumentation given) {
        premain(arguments, given);
    }

    /** Playwright's and Selenium's classes changed as they load (and those loaded already); false when it cannot. */
    static synchronized boolean install() {
        if (installed) {
            return true;
        }
        installed = true;
        try {
            Instrumentation using = instrumentation != null ? instrumentation : ByteBuddyAgent.install();
            new AgentBuilder.Default()
                    .disableClassFormatChanges()
                    .with(AgentBuilder.RedefinitionStrategy.RETRANSFORMATION)
                    .ignore(nameStartsWith("net.bytebuddy."))
                    .type(named(LOCATOR))
                    .transform((builder, type, loader, module, domain) -> builder
                            .visit(Advice.to(NoValue.class).on(isMethod().and(not(isStatic()))
                                    .and(namedOneOf(ACTIONS)).and(returns(void.class))))
                            .visit(Advice.to(Value.class).on(isMethod().and(not(isStatic()))
                                    .and(namedOneOf(ACTIONS)).and(not(returns(void.class))))))
                    .type(named(WEB_DRIVER))
                    .transform((builder, type, loader, module, domain) -> builder
                            .visit(Advice.to(Value.class).on(named("findElement").and(takesArguments(1)))))
                    .installOn(using);
            Run.debug("Playwright's Locator and Selenium's RemoteWebDriver reached");
            return true;
        } catch (Throwable error) {
            Run.warnOnce("agent", "Playwright's and Selenium's calls cannot be reached (" + error
                    + "): tests run as written. Add -javaagent:<selfheal-java.jar> to the test JVM's arguments.");
            return false;
        }
    }

    /** At a void method's start and end: the call is Hooks' (it ran it) or runs as written. */
    public static final class NoValue {
        private NoValue() {
        }

        @Advice.OnMethodEnter(skipOn = Advice.OnNonDefaultValue.class)
        public static Object enter(@Advice.This Object self, @Advice.Origin Method method,
                                   @Advice.AllArguments Object[] arguments) {
            return Hooks.enter(self, method, arguments);
        }

        @Advice.OnMethodExit(onThrowable = Throwable.class)
        public static void exit(@Advice.Enter Object outcome, @Advice.Thrown(readOnly = false) Throwable thrown) {
            if (outcome != null) {
                thrown = Hooks.thrown(outcome);
            }
        }
    }

    /** At a method's start and end that returns a value: Hooks' value (or error), or the call as written. */
    public static final class Value {
        private Value() {
        }

        @Advice.OnMethodEnter(skipOn = Advice.OnNonDefaultValue.class)
        public static Object enter(@Advice.This Object self, @Advice.Origin Method method,
                                   @Advice.AllArguments Object[] arguments) {
            return Hooks.enter(self, method, arguments);
        }

        @Advice.OnMethodExit(onThrowable = Throwable.class)
        public static void exit(@Advice.Enter Object outcome,
                                @Advice.Return(readOnly = false, typing = Assigner.Typing.DYNAMIC) Object returned,
                                @Advice.Thrown(readOnly = false) Throwable thrown) {
            if (outcome != null) {
                Throwable error = Hooks.thrown(outcome);
                if (error != null) {
                    thrown = error;
                } else {
                    returned = Hooks.returned(outcome);
                    thrown = null;
                }
            }
        }
    }
}
