package selfheal;

import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;

import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.File;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.TimeUnit;

/**
 * The pipe to selfheal's engine, as the TypeScript adapter speaks it (selfheal/adapters/playwright/remote.py): one
 * JSON object a line on the engine's stdin and stdout. While the engine answers a request it asks the page (a
 * "call"); each call is answered by the Pages given before the request's answer comes.
 *
 * The engine: SELFHEAL_ENGINE (a packaged engine, scripts/build_engine.py), else SELFHEAL_PYTHON (default python)
 * with -m selfheal. Started in the folder the run starts in; its stderr is copied to the test's.
 */
final class Engine {

    /** The test process's pages, as the engine asks them (count, wait, evaluate ... - remote.py's calls). */
    interface Pages {
        Object call(int page, String op, JsonObject params) throws Exception;
    }

    private final Process process;
    private final BufferedWriter writer;
    private final BufferedReader reader;
    private final Pages pages;
    private int next = 1;
    Set<String> actions = new HashSet<>();
    String mode = "heal";
    String startedTest;                     // the key of the test the engine has started, or null

    static List<String> command() {
        List<String> command = new ArrayList<>();
        String given = Run.setting("SELFHEAL_ENGINE", "selfheal.engine", null);
        if (given != null && !given.isEmpty()) {
            command.add(given);
        } else {
            command.add(Run.setting("SELFHEAL_PYTHON", "selfheal.python", "python"));
            command.add("-m");
            command.add("selfheal");
        }
        command.add("serve-playwright");
        return command;
    }

    Engine(Pages pages, File folder) throws IOException {
        this.pages = pages;
        ProcessBuilder builder = new ProcessBuilder(command()).directory(folder);
        builder.environment().put("PYTHONIOENCODING", "utf-8");
        builder.environment().put("PYTHONUTF8", "1");
        process = builder.start();
        writer = new BufferedWriter(new OutputStreamWriter(process.getOutputStream(), StandardCharsets.UTF_8));
        reader = new BufferedReader(new InputStreamReader(process.getInputStream(), StandardCharsets.UTF_8));
        Thread errors = new Thread(() -> {
            try (BufferedReader lines = new BufferedReader(
                    new InputStreamReader(process.getErrorStream(), StandardCharsets.UTF_8))) {
                for (String line = lines.readLine(); line != null; line = lines.readLine()) {
                    System.err.println(line);
                }
            } catch (IOException error) {
                // the engine is gone
            }
        }, "selfheal-engine-stderr");
        errors.setDaemon(true);
        errors.start();
    }

    /** The engine's answer to a request; IOException when it fails or the engine is gone. */
    synchronized JsonElement request(String method, Map<String, Object> params) throws IOException {
        int id = next++;
        Map<String, Object> message = new LinkedHashMap<>();
        message.put("id", id);
        message.put("method", method);
        message.put("params", params);
        write(message);
        while (true) {
            String line = reader.readLine();
            if (line == null) {
                throw new IOException("selfheal's engine ended");
            }
            JsonObject received;
            try {
                received = Json.parse(line).getAsJsonObject();
            } catch (RuntimeException error) {
                continue;
            }
            Run.debug("<- " + line);
            if (received.has("call")) {
                answer(received);
            } else if (received.has("id") && received.get("id").getAsInt() == id) {
                if (received.has("error") && !received.get("error").isJsonNull()) {
                    throw new IOException(received.get("error").getAsString());
                }
                return received.has("result") ? received.get("result") : JsonNull.INSTANCE;
            }
        }
    }

    private void answer(JsonObject call) throws IOException {
        Map<String, Object> reply = new LinkedHashMap<>();
        reply.put("reply", call.get("call").getAsInt());
        try {
            JsonObject params = call.has("params") && call.get("params").isJsonObject()
                    ? call.getAsJsonObject("params") : new JsonObject();
            reply.put("result", pages.call(call.get("page").getAsInt(), call.get("op").getAsString(), params));
        } catch (Throwable error) {
            String text = String.valueOf(error.getMessage() != null ? error.getMessage() : error);
            reply.put("error", text.length() > 500 ? text.substring(0, 500) : text);
        }
        write(reply);
    }

    private void write(Map<String, Object> message) throws IOException {
        String line = Json.write(message);
        Run.debug("-> " + (line.length() > 300 ? line.substring(0, 300) : line));
        writer.write(line);
        writer.write("\n");
        writer.flush();
    }

    /** The pipe closed: the engine ends (its records are written); waited for a while. */
    void close() {
        try {
            writer.close();
        } catch (IOException error) {
            // gone
        }
        try {
            if (!process.waitFor(120, TimeUnit.SECONDS)) {
                process.destroy();
            }
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
        }
    }
}
