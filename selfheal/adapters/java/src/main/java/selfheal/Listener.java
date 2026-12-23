package selfheal;

import org.junit.platform.engine.TestExecutionResult;
import org.junit.platform.engine.TestSource;
import org.junit.platform.engine.support.descriptor.MethodSource;
import org.junit.platform.launcher.TestExecutionListener;
import org.junit.platform.launcher.TestIdentifier;
import org.junit.platform.launcher.TestPlan;

/**
 * selfheal in a JUnit 5 run: loaded by the JUnit Platform itself (META-INF/services) when selfheal-java is on the
 * test classpath - nothing in the tests changes. When the run starts, Playwright's Locator and Selenium's
 * RemoteWebDriver are reached (Agent); each test's start and result are told to the engines (Run); when the run
 * ends, the report is written.
 *
 * Tests run one at a time in a test process (JUnit's default): a parallel run is not told apart.
 */
public final class Listener implements TestExecutionListener {

    @Override
    public void testPlanExecutionStarted(TestPlan plan) {
        if (Run.off()) {
            return;
        }
        if (present("com.microsoft.playwright.Locator") || present("org.openqa.selenium.WebDriver")) {
            Agent.install();
        }
    }

    @Override
    public void executionStarted(TestIdentifier test) {
        if (!test.isTest() || Run.off()) {
            return;
        }
        String suite = test.getLegacyReportingName();
        String source = null;
        TestSource from = test.getSource().orElse(null);
        if (from instanceof MethodSource) {
            String className = ((MethodSource) from).getClassName();
            suite = Run.suiteOf(className);
            String simple = className.substring(className.lastIndexOf('.') + 1);
            source = Run.sourceOf(className, (simple.contains("$") ? simple.substring(0, simple.indexOf('$')) : simple)
                    + ".java");
        }
        String name = test.getDisplayName();
        if (name.endsWith("()")) {
            name = name.substring(0, name.length() - 2);
        }
        Run.startTest(new Run.Test(test.getUniqueId(), suite, name, source));
    }

    @Override
    public void executionFinished(TestIdentifier test, TestExecutionResult result) {
        if (!test.isTest() || Run.current() == null || !test.getUniqueId().equals(Run.current().key)) {
            return;
        }
        boolean failed = result.getStatus() != TestExecutionResult.Status.SUCCESSFUL;
        String message = result.getThrowable().map(error -> String.valueOf(error.getMessage())).orElse("");
        Run.endTest(failed, failed ? message : "");
    }

    @Override
    public void testPlanExecutionFinished(TestPlan plan) {
        Run.close();
    }

    private static boolean present(String name) {
        try {
            Class.forName(name, false, Thread.currentThread().getContextClassLoader());
            return true;
        } catch (ClassNotFoundException | LinkageError error) {
            return false;
        }
    }
}
