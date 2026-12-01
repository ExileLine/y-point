const http = require("node:http");

http.createServer(async (req, res) => {
  if (req.method !== "POST" || req.url !== "/v1/chat/completions") {
    res.writeHead(501).end();
    return;
  }
  if (!(await pm.state.get("it02-model:rate-limit-sent"))) {
    await pm.state.set("it02-model:rate-limit-sent", true);
    res.writeHead(429, { "Content-Type": "application/json", "Retry-After": "1" });
    res.end(JSON.stringify({ error: { message: "controlled rate limit", code: "rate_limit_exceeded" } }));
    return;
  }
  const chunk = {
    id: "chatcmpl-it02",
    object: "chat.completion.chunk",
    created: 1,
    model: "local-model",
    choices: [{ index: 0, delta: { role: "assistant", content: "OK" }, finish_reason: null }],
  };
  res.writeHead(200, { "Content-Type": "text/event-stream" });
  res.write(`data: ${JSON.stringify(chunk)}\n\n`);
  chunk.choices[0] = { index: 0, delta: {}, finish_reason: "stop" };
  res.end(`data: ${JSON.stringify(chunk)}\n\ndata: [DONE]\n\n`);
}).listen(process.env.PORT);
