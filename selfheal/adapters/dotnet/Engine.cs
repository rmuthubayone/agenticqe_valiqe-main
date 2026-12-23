using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;

namespace Selfheal
{
    /// <summary>
    /// The pipe to selfheal's engine, as the TypeScript adapter speaks it (selfheal/adapters/playwright/remote.py):
    /// one JSON object a line on the engine's stdin and stdout. While the engine answers a request it asks the page
    /// (a "call"); each call is answered (pages) before the request's answer comes.
    ///
    /// The engine: SELFHEAL_ENGINE (a packaged engine, scripts/build_engine.py), else SELFHEAL_PYTHON (default
    /// python) with -m selfheal. Started in the project's folder; its stderr is copied to the test's.
    /// </summary>
    internal sealed class Engine
    {
        internal delegate Task<object> Pages(int page, string op, JsonObject parameters);

        private readonly Process process;
        private readonly Pages pages;
        private readonly SemaphoreSlim one = new SemaphoreSlim(1, 1);
        private int next = 1;
        internal HashSet<string> Actions = new HashSet<string>();
        internal string Mode = "heal";
        internal string StartedTest;            // the key of the test the engine has started, or null

        internal Engine(Pages pages, string folder)
        {
            this.pages = pages;
            var given = Environment.GetEnvironmentVariable("SELFHEAL_ENGINE");
            var start = new ProcessStartInfo
            {
                WorkingDirectory = folder, UseShellExecute = false, CreateNoWindow = true,
                RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
                StandardInputEncoding = new UTF8Encoding(false), StandardOutputEncoding = new UTF8Encoding(false),
                StandardErrorEncoding = new UTF8Encoding(false),
            };
            if (!string.IsNullOrEmpty(given))
            {
                start.FileName = given;
            }
            else
            {
                start.FileName = Environment.GetEnvironmentVariable("SELFHEAL_PYTHON") is { Length: > 0 } python
                    ? python : "python";
                start.ArgumentList.Add("-m");
                start.ArgumentList.Add("selfheal");
            }
            start.ArgumentList.Add("serve-playwright");
            start.Environment["PYTHONIOENCODING"] = "utf-8";
            start.Environment["PYTHONUTF8"] = "1";
            process = Process.Start(start) ?? throw new IOException("selfheal's engine did not start");
            process.ErrorDataReceived += (_, line) =>
            {
                if (line.Data != null) Console.Error.WriteLine(line.Data);
            };
            process.BeginErrorReadLine();
        }

        /// <summary>The engine's answer to a request; IOException when it fails or the engine is gone.</summary>
        internal async Task<JsonNode> RequestAsync(string method, JsonObject parameters)
        {
            await one.WaitAsync().ConfigureAwait(false);
            try
            {
                int id = next++;
                await WriteAsync(new JsonObject { ["id"] = id, ["method"] = method, ["params"] = parameters });
                while (true)
                {
                    var line = await process.StandardOutput.ReadLineAsync().ConfigureAwait(false);
                    if (line == null) throw new IOException("selfheal's engine ended");
                    JsonObject received;
                    try
                    {
                        received = JsonNode.Parse(line) as JsonObject;
                    }
                    catch (JsonException)
                    {
                        continue;
                    }
                    if (received == null) continue;
                    Run.Debug("<- " + Run.Cut(line, 300));
                    if (received.ContainsKey("call"))
                    {
                        await AnswerAsync(received);
                    }
                    else if (received["id"] is JsonValue got && got.GetValue<int>() == id)
                    {
                        if (received["error"] is JsonNode error && error.GetValueKind() == JsonValueKind.String)
                            throw new IOException(error.GetValue<string>());
                        return received["result"];
                    }
                }
            }
            finally
            {
                one.Release();
            }
        }

        private async Task AnswerAsync(JsonObject call)
        {
            var reply = new JsonObject { ["reply"] = call["call"].GetValue<int>() };
            try
            {
                var parameters = call["params"] as JsonObject ?? new JsonObject();
                var result = await pages(call["page"].GetValue<int>(), call["op"].GetValue<string>(), parameters);
                reply["result"] = Json.Node(result);
            }
            catch (Exception error)
            {
                var text = (error is System.Reflection.TargetInvocationException { InnerException: { } inner }
                    ? inner : error).Message;
                reply["error"] = Run.Cut(text, 500);
            }
            await WriteAsync(reply);
        }

        private async Task WriteAsync(JsonObject message)
        {
            var line = message.ToJsonString();
            Run.Debug("-> " + Run.Cut(line, 300));
            await process.StandardInput.WriteAsync(line + "\n").ConfigureAwait(false);
            await process.StandardInput.FlushAsync().ConfigureAwait(false);
        }

        /// <summary>The pipe closed: the engine ends (its records are written); waited for a while.</summary>
        internal void Close()
        {
            try
            {
                process.StandardInput.Close();
            }
            catch (Exception)
            {
                // gone
            }
            if (!process.WaitForExit(120_000))
            {
                try { process.Kill(); } catch (Exception) { /* gone */ }
            }
        }
    }

    /// <summary>JSON for the pipe: a .NET value as a node, a node as a plain value for a page script.</summary>
    internal static class Json
    {
        internal static JsonNode Node(object value)
        {
            switch (value)
            {
                case null: return null;
                case JsonNode node: return node;
                case JsonElement element: return JsonNode.Parse(element.GetRawText());
                default: return JsonSerializer.SerializeToNode(value);
            }
        }

        internal static object Plain(JsonNode node)
        {
            switch (node)
            {
                case null: return null;
                case JsonObject map:
                    var found = new Dictionary<string, object>();
                    foreach (var pair in map) found[pair.Key] = Plain(pair.Value);
                    return found;
                case JsonArray list:
                    var items = new List<object>();
                    foreach (var item in list) items.Add(Plain(item));
                    return items;
                default:
                    var element = node.GetValue<JsonElement>();
                    return element.ValueKind switch
                    {
                        JsonValueKind.True => true,
                        JsonValueKind.False => false,
                        JsonValueKind.Number => element.GetDouble(),
                        JsonValueKind.String => element.GetString(),
                        _ => null,
                    };
            }
        }

        internal static string String(JsonNode node, string key)
        {
            var value = (node as JsonObject)?[key];
            return value != null && value.GetValueKind() == JsonValueKind.String ? value.GetValue<string>() : null;
        }
    }
}
