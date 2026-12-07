// ace's public key list for Web Bot Auth, at the address the standard names
// (draft-meunier-http-message-signatures-directory). FastAPI holds the key and
// signs the list (backend/app/api/routers/bot.py); this handler only passes it
// on with its signature headers. Public on purpose: it holds a public key and
// nothing else. When ace signs nothing it answers 404.

export const dynamic = "force-dynamic";

const PASSED = ["content-type", "signature", "signature-input", "cache-control"];

export async function GET(): Promise<Response> {
  const origin = process.env.API_ORIGIN ?? "http://127.0.0.1:8000";

  let upstream: Response;
  try {
    upstream = await fetch(`${origin}/api/bot/key-directory`, { cache: "no-store", redirect: "manual" });
  } catch {
    return new Response("ace's API is not answering.", {
      status: 502,
      headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" },
    });
  }

  if (upstream.status !== 200) {
    return new Response(null, { status: 404, headers: { "cache-control": "no-store" } });
  }

  const out = new Headers();
  for (const name of PASSED) {
    const value = upstream.headers.get(name);
    if (value) out.set(name, value);
  }
  return new Response(await upstream.arrayBuffer(), { status: 200, headers: out });
}
