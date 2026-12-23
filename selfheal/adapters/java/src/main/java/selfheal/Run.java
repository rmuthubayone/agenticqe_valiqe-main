package selfheal;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;

import java.io.File;
import java.io.FileWriter;
import java.io.IOException;
import java.io.PrintWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Stream;

/**
 * The test process's run: the test now running (the JUnit listener says), and one engine per kind of page -
 * Playwright's pages and WebDrivers - opened when a test first acts on one. The first engine opened moves the output
 * folder's earlier run to its history; each writes its records, and the report is written when the run ends.
 *
 * Settings (the environment, or a system property): SELFHEAL_OUTPUT / selfheal.output (default selfheal-output in
 * the folder the run starts in), SELFHEAL_CONFIG (selfheal.json there), SELFHEAL_MODE / selfheal.mode,
 * SELFHEAL_ENGINE, SELFHEAL_PYTHON, SELFHEAL_DEBUG=1 (the pipe's messages on stderr; or a file to append to).
 */
final class Run {

    /** A test: its key (JUnit's unique id), its suite (the class's source file), its name and source file. */
    static final class Test {
        final String key;
        final String suite;
        final String name;
        final String source;

        Test(String key, String suite, String name, String source) {
            this.key = key;
            this.suite = suite;
            this.name = name;
            this.source = source;
        }
    }

    static final String PLAYWRIGHT = "playwright";
    static final String SELENIUM = "selenium";
    private static final String[] SKIPPED = {"java.", "javax.", "jdk.", "sun.", "com.sun.", "selfheal.",
        "net.bytebuddy.", "com.microsoft.playwright.", "org.openqa.selenium.", "org.junit.", "org.apache.maven.",
        "com.google.gson.", "org.gradle.", "kotlin.coroutines."};

    private static Test current;
    private static final Map<String, Engine> ENGINES = new HashMap<>();
    private static final Set<String> FAILED = new HashSet<>();
    private static final Set<String> WARNED = new HashSet<>();
    private static final Map<String, String> SOURCES = new HashMap<>();
    private static boolean archived;

    private Run() {
    }

    static String setting(String variable, String property, String fallback) {
        String found = System.getenv(variable);
        if (found == null || found.isEmpty()) {
            found = System.getProperty(property);
        }
        return found == null || found.isEmpty() ? fallback : found;
    }

    static File root() {
        return new File(System.getProperty("user.dir")).getAbsoluteFile();
    }

    static boolean off() {
        return "off".equalsIgnoreCase(setting("SELFHEAL_MODE", "selfheal.mode", ""));
    }

    static synchronized void warnOnce(String key, String message) {
        if (WARNED.add(key)) {
            System.err.println("[selfheal] " + message);
        }
    }

    static void debug(String message) {
        String where = System.getenv("SELFHEAL_DEBUG");
        if (where == null || where.isEmpty()) {
            return;
        }
        String line = "[selfheal] " + ProcessHandle.current().pid() + " " + message;
        if ("1".equals(where)) {
            System.err.println(line);
            return;
        }
        try (PrintWriter out = new PrintWriter(new FileWriter(where, StandardCharsets.UTF_8, true))) {
            out.println(line);
        } catch (IOException error) {
            // nowhere to write
        }
    }

    // -------------------------------------------------------- tests (the listener's)

    static synchronized void startTest(Test test) {
        current = test;
    }

    static synchronized Test current() {
        return current;
    }

    /** The test ended: each engine that started it is told its result. */
    static synchronized void endTest(boolean failed, String message) {
        Test ended = current;
        current = null;
        if (ended == null) {
            return;
        }
        for (Engine engine : ENGINES.values()) {
            if (ended.key.equals(engine.startedTest)) {
                engine.startedTest = null;
                try {
                    engine.request("end_test", Json.object("failed", failed,
                            "message", message == null ? "" : cut(message, 2000)));
                } catch (IOException error) {
                    // the engine is gone: nothing to record
                }
            }
        }
    }

    /** The run ended: each engine closes and writes the run's report (each one's records with the others'). */
    static synchronized void close() {
        for (Engine engine : ENGINES.values()) {
            try {
                engine.request("close", Json.object("write_report", true));
            } catch (IOException error) {
                // gone
            }
            engine.close();
        }
        ENGINES.clear();
        FAILED.add(PLAYWRIGHT);
        FAILED.add(SELENIUM);
    }

    // -------------------------------------------------------- engines

    /** The engine for this kind of page, opened the first time; null when it cannot run (said once). */
    static synchronized Engine engine(String kind, Engine.Pages pages) {
        Engine found = ENGINES.get(kind);
        if (found != null || FAILED.contains(kind)) {
            return found;
        }
        try {
            File root = root();
            Engine opened = new Engine(pages, root);
            String output = new File(setting("SELFHEAL_OUTPUT", "selfheal.output", "selfheal-output")).isAbsolute()
                    ? setting("SELFHEAL_OUTPUT", "selfheal.output", "selfheal-output")
                    : new File(root, setting("SELFHEAL_OUTPUT", "selfheal.output", "selfheal-output")).getPath();
            Map<String, Object> params = Json.object("output_dir", output, "root", root.getPath(),
                    "mode", setting("SELFHEAL_MODE", "selfheal.mode", null),
                    "adapter", kind + "-java", "archive", !archived, "page", kind);
            JsonObject result = opened.request("open", params).getAsJsonObject();
            archived = true;
            opened.mode = Json.string(result, "mode");
            if (result.has("actions")) {
                for (JsonElement action : result.getAsJsonArray("actions")) {
                    opened.actions.add(action.getAsString());
                }
            }
            ENGINES.put(kind, opened);
            if ("off".equals(opened.mode)) {
                FAILED.add(kind);
                return null;
            }
            return opened;
        } catch (IOException | RuntimeException error) {
            FAILED.add(kind);
            warnOnce("engine", "the engine could not start (" + error.getMessage() + "): tests run as written. "
                    + "Set SELFHEAL_ENGINE to a packaged engine, or SELFHEAL_PYTHON to the Python with selfheal.");
            return null;
        }
    }

    /** The test now running started in this engine (the engine numbers its steps from 1). */
    static synchronized void ensureTest(Engine engine, Test test) throws IOException {
        if (test.key.equals(engine.startedTest)) {
            return;
        }
        engine.request("start_test", Json.object("suite", test.suite, "test", test.suite + " > " + test.name,
                "source", test.source, "attempt", null));
        engine.startedTest = test.key;
    }

    // -------------------------------------------------------- where a call is in the test code

    /** {"functions": [Class.method, ...] closest first, "source": file, "line": n} of the test code's frames. */
    static Map<String, Object> where(StackTraceElement[] stack) {
        List<String> functions = new ArrayList<>();
        String source = null;
        Integer line = null;
        for (StackTraceElement frame : stack) {
            String name = frame.getClassName();
            if (skipped(name)) {
                continue;
            }
            if (source == null && frame.getFileName() != null) {
                source = sourceOf(name, frame.getFileName());
                line = frame.getLineNumber() > 0 ? frame.getLineNumber() : null;
            }
            String method = frame.getMethodName();
            if (method.startsWith("lambda$") || method.startsWith("access$") || method.equals("<init>")) {
                continue;
            }
            String simple = name.substring(name.lastIndexOf('.') + 1);
            simple = simple.substring(simple.lastIndexOf('$') + 1);
            functions.add(simple + "." + method);
        }
        Map<String, Object> found = new LinkedHashMap<>();
        found.put("functions", functions);
        found.put("source", source);
        found.put("line", line);
        return found;
    }

    static boolean skipped(String className) {
        for (String prefix : SKIPPED) {
            if (className.startsWith(prefix)) {
                return true;
            }
        }
        return className.contains("$$") || className.contains("$Proxy");
    }

    /** The .java file of a class (src/test/java, src/main/java, else found under the root), or its file name. */
    static synchronized String sourceOf(String className, String fileName) {
        String top = className.contains("$") ? className.substring(0, className.indexOf('$')) : className;
        String key = top + "|" + fileName;
        if (SOURCES.containsKey(key)) {
            return SOURCES.get(key);
        }
        String folder = top.contains(".") ? top.substring(0, top.lastIndexOf('.')).replace('.', '/') : "";
        String relative = folder.isEmpty() ? fileName : folder + "/" + fileName;
        Path root = root().toPath();
        String found = null;
        for (String base : new String[] {"src/test/java", "src/main/java", "src/test/kotlin", "src"}) {
            Path candidate = root.resolve(base).resolve(relative);
            if (Files.isRegularFile(candidate)) {
                found = candidate.toString();
                break;
            }
        }
        if (found == null) {
            try (Stream<Path> walk = Files.walk(root, 12)) {
                found = walk.filter(path -> path.endsWith(Paths.get(relative))
                                && !root.relativize(path).toString().replace('\\', '/').matches("(.*/)?(target|build)/.*"))
                        .map(Path::toString).findFirst().orElse(null);
            } catch (IOException | RuntimeException error) {
                found = null;
            }
        }
        SOURCES.put(key, found != null ? found : fileName);
        return SOURCES.get(key);
    }

    /** A test class's suite name: its source file from the root (src/test/java/shop/CartTest.java), else its name. */
    static String suiteOf(String className) {
        String simple = className.substring(className.lastIndexOf('.') + 1);
        String source = sourceOf(className, (simple.contains("$") ? simple.substring(0, simple.indexOf('$')) : simple)
                + ".java");
        Path path = Paths.get(source);
        if (path.isAbsolute()) {
            try {
                return root().toPath().relativize(path).toString().replace('\\', '/');
            } catch (IllegalArgumentException error) {
                return className;
            }
        }
        return className;
    }

    static String cut(String text, int most) {
        return text.length() > most ? text.substring(0, most) : text;
    }
}
