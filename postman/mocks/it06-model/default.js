const http = require("node:http");

http.createServer(async (req, res) => {
  if (req.method === "POST" && req.url === "/v1/embeddings") {
    const payload = typeof req.body === "string" ? JSON.parse(req.body) : req.body;
    const text = payload?.input?.[0];
    if (payload?.model !== "it06-embedding" || payload?.input?.length !== 1 || typeof text !== "string") {
      res.writeHead(400, { "Content-Type": "application/json" }).end(JSON.stringify({ error: "unexpected embeddings request" }));
      return;
    }
    if (text === "项目复盘报告") {
      res.writeHead(429, { "Content-Type": "application/json", "Retry-After": "1" }).end(JSON.stringify({ error: "controlled embedding rate limit" }));
      return;
    }
    const vector = text.startsWith("发布日志") ? [0, 1] : [1, 0];
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ data: [{ embedding: vector, index: 0 }], usage: { prompt_tokens: 8 } }));
    return;
  }
  if (req.method !== "POST" || req.url !== "/v1/chat/completions") {
    res.writeHead(501).end();
    return;
  }
  const input = typeof req.body === "string" ? JSON.parse(req.body) : req.body;
  const fact = "发给我的项目周报，风险固定放在第一节。";
  if (!input || input.stream === true || input.messages?.at(-1)?.content !== fact) {
    res.writeHead(400, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ error: { message: "unexpected extraction request" } }));
    return;
  }
  if (!(await pm.state.get("it06-model:rate-limit-sent"))) {
    await pm.state.set("it06-model:rate-limit-sent", true);
    res.writeHead(429, { "Content-Type": "application/json", "Retry-After": "1" });
    res.end(JSON.stringify({ error: { message: "controlled rate limit", code: "rate_limit_exceeded" } }));
    return;
  }
  res.writeHead(200, { "Content-Type": "application/json" });
  res.end(JSON.stringify({
    id: "chatcmpl-it06",
    object: "chat.completion",
    created: 1,
    model: "test",
    choices: [{ index: 0, message: { role: "assistant", content: JSON.stringify([{ title: "周报格式", evidence: fact }]) }, finish_reason: "stop" }],
  }));
}).listen(process.env.PORT);
