package selfheal;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import org.openqa.selenium.By;
import org.openqa.selenium.JavascriptExecutor;
import org.openqa.selenium.Keys;
import org.openqa.selenium.OutputType;
import org.openqa.selenium.TakesScreenshot;
import org.openqa.selenium.WebDriver;
import org.openqa.selenium.WebElement;
import org.openqa.selenium.interactions.Actions;
import org.openqa.selenium.logging.LogEntry;
import org.openqa.selenium.support.ui.Select;

import java.io.File;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Selenium for Java: WebDriver.findElement(By) checked and healed before it runs (RemoteWebDriver: ChromeDriver,
 * FirefoxDriver, a RemoteWebDriver of a grid). Its By is sent as a selector the engine reads - By.id("pay") as
 * id=pay, By.cssSelector as css=, By.xpath as xpath=, By.name, className, tagName, linkText, partialLinkText as the
 * CSS or XPath they mean (code_locator.webdriver_selector says the same) - and a heal comes back as id=, css= or
 * xpath= (remote.py's RemoteSeleniumPage). A healed call finds the element with that By; one with nothing to heal
 * fails fast (the implicit wait set short for it). The step is named by what the line does with the element
 * (actionAfter: .click() is a click), else findElement.
 *
 * Left as written: findElements (it may expect none), a call inside a WebDriverWait (FluentWait: the wait handles a
 * missing element itself), WebElement.findElement (an element's own search), another By (ByChained, relative
 * locators), frames (switchTo().frame: the page asked is the frame the driver is in).
 */
final class WebDriverHooks {
    private static final Map<Integer, WebDriver> DRIVERS = new LinkedHashMap<>();
    private static final Map<WebDriver, Integer> IDS = new IdentityHashMap<>();
    static final Engine.Pages CALLS = WebDriverHooks::call;

    private WebDriverHooks() {
    }

    /** By as the selector the engine reads, or null for one it does not take. */
    static String selectorOf(By by) {
        String text = String.valueOf(by);
        int colon = text.indexOf(": ");
        if (!text.startsWith("By.") || colon < 0) {
            return null;
        }
        String how = text.substring(3, colon);
        String value = text.substring(colon + 2);
        switch (how) {
            case "id": return "id=" + value;
            case "cssSelector": return "css=" + value;
            case "xpath": return "xpath=" + value;
            case "name": return "css=[name=\"" + value + "\"]";
            case "className": return "css=." + value;
            case "tagName": return "css=" + value;
            case "linkText": return "xpath=//a[normalize-space(.)=\"" + value + "\"]";
            case "partialLinkText": return "xpath=//a[contains(normalize-space(.), \"" + value + "\")]";
            default: return null;
        }
    }

    /** The By for a selector (id=, css=, xpath=; //... an XPath, anything else CSS). */
    static By byOf(String selector) {
        if (selector.startsWith("id=")) {
            return By.id(selector.substring(3));
        }
        if (selector.startsWith("css=")) {
            return By.cssSelector(selector.substring(4));
        }
        if (selector.startsWith("xpath=")) {
            return By.xpath(selector.substring(6));
        }
        if (selector.startsWith("//") || selector.startsWith("(//")) {
            return By.xpath(selector);
        }
        return By.cssSelector(selector);
    }

    static Object step(Object self, Method method, Object[] arguments) {
        Run.Test test = Run.current();
        if (test == null || arguments.length != 1 || !(arguments[0] instanceof By)) {
            return null;
        }
        String selector = selectorOf((By) arguments[0]);
        StackTraceElement[] stack = new Throwable().getStackTrace();
        if (selector == null || inWait(stack)) {
            return null;
        }
        WebDriver driver = (WebDriver) self;
        Engine engine = Run.engine(Run.SELENIUM, CALLS);
        if (engine == null || !engine.actions.contains("findElement")) {
            return null;
        }
        boolean earlier = Hooks.BUSY.get();
        Hooks.BUSY.set(Boolean.TRUE);
        JsonObject decided;
        Duration implicit = implicitWait(driver);
        try {
            Map<String, Object> where = Run.where(stack);
            String action = actionAfter((String) where.get("source"), (Integer) where.get("line"));
            if (!engine.actions.contains(action)) {
                action = "findElement";
            }
            Map<String, Object> call = Json.object("page", idOf(driver), "method", action,
                    "selector", selector, "timeout_s", implicit == null ? 0.0 : implicit.toMillis() / 1000.0);
            call.putAll(where);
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
        Object[] run = used == null || used.equals(selector) ? arguments : new Object[] {byOf(used)};
        JsonElement failFast = decided.get("fail_fast_ms");
        boolean shortened = failFast != null && !failFast.isJsonNull() && implicit != null;
        if (shortened) {
            setImplicitWait(driver, Duration.ofMillis(failFast.getAsLong()));
        }
        Hooks.Outcome outcome;
        try {
            outcome = Hooks.run(method, self, run);
        } finally {
            if (shortened) {
                setImplicitWait(driver, implicit);
            }
        }
        JsonElement token = decided.get("token");
        if (token != null && !token.isJsonNull()) {
            Hooks.BUSY.set(Boolean.TRUE);
            try {
                JsonElement after = engine.request("after", Json.object("token", token.getAsInt(),
                        "passed", outcome.error == null,
                        "message", outcome.error == null ? "" : Hooks.message(outcome.error)));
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

    /**
     * What the test does with the element, read from the call's line: driver.findElement(...).click() is a click,
     * .sendKeys a fill, .clear a clear, .getText a textContent, .getAttribute a getAttribute, .isSelected an isChecked,
     * new Select(driver.findElement(...)) a selectOption (the engine's names: config playwright.actions). Evidence of
     * which element it is; findElement when the line says nothing.
     */
    static String actionAfter(String source, Integer line) {
        String text = lineOf(source, line);
        int call = text.indexOf("findElement(");
        if (call < 0) {
            return "findElement";
        }
        if (text.substring(0, call).matches(".*new\\s+Select\\s*\\(\\s*\\w*\\.?\\s*$")) {
            return "selectOption";
        }
        int depth = 0;
        int end = -1;
        for (int i = call + "findElement".length(); i < text.length(); i++) {
            char c = text.charAt(i);
            if (c == '(') {
                depth++;
            } else if (c == ')' && --depth == 0) {
                end = i + 1;
                break;
            }
        }
        java.util.regex.Matcher next = end < 0 ? null
                : java.util.regex.Pattern.compile("^\\s*\\.\\s*(\\w+)\\s*\\(").matcher(text.substring(end));
        if (next == null || !next.find()) {
            return "findElement";
        }
        switch (next.group(1)) {
            case "click": case "submit": return "click";
            case "sendKeys": return "fill";
            case "clear": return "clear";
            case "getText": return "textContent";
            case "getAttribute": case "getDomAttribute": case "getDomProperty": return "getAttribute";
            case "isSelected": return "isChecked";
            default: return "findElement";
        }
    }

    private static final Map<String, List<String>> LINES = new java.util.HashMap<>();

    private static synchronized String lineOf(String source, Integer line) {
        if (source == null || line == null || line < 1) {
            return "";
        }
        List<String> lines = LINES.computeIfAbsent(source, path -> {
            try {
                return Files.readAllLines(Paths.get(path));
            } catch (Exception error) {
                return new ArrayList<>();
            }
        });
        return line <= lines.size() ? lines.get(line - 1) : "";
    }

    /** True for a call made by a WebDriverWait (FluentWait.until): it waits for the element itself. */
    private static boolean inWait(StackTraceElement[] stack) {
        for (StackTraceElement frame : stack) {
            if (frame.getClassName().startsWith("org.openqa.selenium.support.ui.FluentWait")) {
                return true;
            }
        }
        return false;
    }

    private static Duration implicitWait(WebDriver driver) {
        try {
            return driver.manage().timeouts().getImplicitWaitTimeout();
        } catch (RuntimeException error) {
            return null;
        }
    }

    private static void setImplicitWait(WebDriver driver, Duration wait) {
        try {
            driver.manage().timeouts().implicitlyWait(wait);
        } catch (RuntimeException error) {
            // left as it is
        }
    }

    // -------------------------------------------------------- the page, as the engine asks it

    private static synchronized int idOf(WebDriver driver) {
        Integer known = IDS.get(driver);
        if (known != null) {
            return known;
        }
        int id = DRIVERS.size() + 1;
        DRIVERS.put(id, driver);
        IDS.put(driver, id);
        return id;
    }

    private static List<WebElement> elements(WebDriver driver, String selector) {
        return driver.findElements(byOf(selector));
    }

    static Object call(int id, String op, JsonObject params) throws Exception {
        WebDriver driver = DRIVERS.get(id);
        if (driver == null) {
            throw new IllegalStateException("the driver is closed");
        }
        String selector = Json.string(params, "selector");
        switch (op) {
            case "count":
                return elements(driver, selector).size();
            case "wait": {
                long deadline = System.currentTimeMillis() + params.get("ms").getAsLong();
                while (true) {
                    if (!elements(driver, selector).isEmpty()) {
                        return true;
                    }
                    if (System.currentTimeMillis() >= deadline) {
                        return false;
                    }
                    Thread.sleep(200);
                }
            }
            case "evaluate": {
                JavascriptExecutor script = (JavascriptExecutor) driver;
                Object argument = Json.plain(params.get("arg"));
                String source = Json.string(params, "script");
                if (selector == null) {
                    return script.executeScript("return (" + source + ")(arguments[0]);", argument);
                }
                List<WebElement> found = elements(driver, selector);
                if (found.isEmpty()) {
                    return null;
                }
                return script.executeScript("return (" + source + ")(arguments[0], arguments[1]);", found.get(0),
                        argument);
            }
            case "screenshot": {
                File shot = ((TakesScreenshot) driver).getScreenshotAs(OutputType.FILE);
                Files.copy(shot.toPath(), Paths.get(Json.string(params, "path")), StandardCopyOption.REPLACE_EXISTING);
                return true;
            }
            case "settle": {
                long deadline = System.currentTimeMillis() + params.get("ms").getAsLong();
                while (System.currentTimeMillis() < deadline) {
                    if ("complete".equals(((JavascriptExecutor) driver).executeScript("return document.readyState"))) {
                        return true;
                    }
                    Thread.sleep(100);
                }
                return false;
            }
            case "act":
                return act(driver, params.getAsJsonObject("step"));
            case "errors": {
                List<String> found = new ArrayList<>();
                try {
                    for (LogEntry entry : driver.manage().logs().get("browser")) {
                        if ("SEVERE".equals(entry.getLevel().getName())) {
                            found.add("console: " + entry.getMessage());
                        }
                    }
                } catch (RuntimeException error) {
                    return found;
                }
                return found.size() > 5 ? found.subList(found.size() - 5, found.size()) : found;
            }
            case "pages":
                return driver.getWindowHandles().size();
            case "in_frame":
                return null;
            default:
                throw new IllegalArgumentException("no page call " + op);
        }
    }

    /** A step a person showed or described, done: true, or why not. */
    private static Object act(WebDriver driver, JsonObject step) {
        String action = String.valueOf(Json.string(step, "action"));
        String value = Json.string(step, "value");
        try {
            WebElement element = elements(driver, Json.string(step, "selector")).get(0);
            switch (action) {
                case "click": element.click(); break;
                case "fill":
                    element.clear();
                    element.sendKeys(value == null ? "" : value);
                    break;
                case "select": new Select(element).selectByValue(value == null ? "" : value); break;
                case "press": {
                    String key = Json.string(step, "key") != null ? Json.string(step, "key") : "Enter";
                    Keys named = null;
                    for (Keys each : Keys.values()) {
                        if (each.name().equalsIgnoreCase(key)) {
                            named = each;
                        }
                    }
                    element.sendKeys(named != null ? named : key);
                    break;
                }
                case "check":
                case "uncheck":
                    if (element.isSelected() != action.equals("check")) {
                        element.click();
                    }
                    break;
                case "hover": new Actions(driver).moveToElement(element).perform(); break;
                default: return "no action " + action;
            }
            return true;
        } catch (RuntimeException error) {
            return Run.cut(String.valueOf(error.getMessage()).replaceAll("\\s+", " "), 400);
        }
    }
}
