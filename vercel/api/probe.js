export default async function handler(req, res) {
  if (req.method !== "GET") {
    return res.status(405).json({ error: "Method not allowed" });
  }

  const rawUrl = String(req.query.url || "").trim().replace(/\/+$/, "");
  if (!/^https?:\/\/[^/\s]+/i.test(rawUrl)) {
    return res.status(400).json({ error: "Invalid node URL. Must start with http:// or https://" });
  }

  const auth = String(req.headers["x-node-auth"] || "youshallnotpass");
  const t0 = Date.now();

  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 7000);

    const [verRes, statsRes] = await Promise.all([
      fetch(`${rawUrl}/version`, { signal: controller.signal }),
      fetch(`${rawUrl}/v4/stats`, {
        headers: { Authorization: auth },
        signal: controller.signal,
      }),
    ]);

    clearTimeout(timer);
    const ms = Date.now() - t0;
    const version = (await verRes.text()).trim();
    const stats = await statsRes.text();

    return res.status(200).json({
      ok: verRes.ok && statsRes.ok,
      status: verRes.status,
      statsStatus: statsRes.status,
      latencyMs: ms,
      version,
      stats,
    });
  } catch (err) {
    return res.status(502).json({
      ok: false,
      error: err?.name === "AbortError" ? "Request timed out (7s)" : String(err?.message || err),
    });
  }
}
