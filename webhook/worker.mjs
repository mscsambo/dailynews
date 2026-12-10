const workflow = "https://api.github.com/repos/mscsambo/dailynews/actions/workflows/telegram_approvals.yml/dispatches";
const approveAction = "dailynews:approve:v1";
const fetchAction = "dailynews:fetch:v1";
const draftPrefix = "🤖 ព័ត៌មានថ្មីៗអំពី AI — ";
const fetchMenu = "Tap Fetch News Now to request a new private Khmer news draft.";
const encoder = new TextEncoder();

function callbackFrom(update, reviewId) {
  const query = update?.callback_query;
  const message = query?.message;
  if (query?.from?.id !== reviewId || message?.chat?.id !== reviewId || message.chat.type !== "private") {
    return null;
  }
  if (!Number.isSafeInteger(message.message_id) || message.message_id <= 0 ||
      typeof query.id !== "string" || !/^[A-Za-z0-9_-]{1,128}$/.test(query.id)) {
    return null;
  }
  const isDraft = typeof message.text === "string" && message.text.startsWith(draftPrefix);
  const canApprove = query.data === approveAction && isDraft;
  const canFetch = query.data === fetchAction && (isDraft || message.text === fetchMenu);
  if (!canApprove && !canFetch) return null;

  return {
    id: query.id,
    action: query.data,
    message_id: message.message_id,
    review_id: reviewId,
    timestamp: Math.floor(Date.now() / 1000),
  };
}

function matchingSecret(actual, expected) {
  if (actual?.length !== expected.length) return false;
  let difference = 0;
  for (let i = 0; i < expected.length; i++) {
    difference |= actual.charCodeAt(i) ^ expected.charCodeAt(i);
  }
  return difference === 0;
}

async function sign(payload, secret) {
  const key = await crypto.subtle.importKey(
    "raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"],
  );
  const signature = await crypto.subtle.sign("HMAC", key, encoder.encode(payload));
  return Array.from(new Uint8Array(signature), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if (path !== "/telegram" && path !== "/health") return new Response(null, { status: 404 });
    const secret = env.TELEGRAM_WEBHOOK_SECRET;
    const reviewId = Number(env.TELEGRAM_REVIEW_CHAT_ID);
    if (!/^[A-Za-z0-9_-]{32,256}$/.test(secret ?? "") || !env.GITHUB_ACTIONS_TOKEN ||
        !Number.isSafeInteger(reviewId) || reviewId <= 0) {
      return new Response(null, { status: 503 });
    }
    if (!matchingSecret(request.headers.get("X-Telegram-Bot-Api-Secret-Token"), secret)) {
      return new Response(null, { status: 403 });
    }
    if (path === "/health" && request.method === "GET") return new Response(null, { status: 204 });
    if (path !== "/telegram" || request.method !== "POST") return new Response(null, { status: 405 });

    let update;
    try {
      update = await request.json();
    } catch {
      return new Response(null, { status: 400 });
    }
    const callback = callbackFrom(update, reviewId);
    if (!callback) return new Response(null, { status: 204 });

    const payload = JSON.stringify(callback);
    const signature = await sign(payload, secret);
    try {
      const response = await fetch(workflow, {
        method: "POST",
        redirect: "manual",
        headers: {
          Authorization: `Bearer ${env.GITHUB_ACTIONS_TOKEN}`,
          Accept: "application/vnd.github+json",
          "Content-Type": "application/json",
          "User-Agent": "dailynews-telegram-webhook",
        },
        body: JSON.stringify({
          ref: "main",
          inputs: { webhook_callback: payload, webhook_signature: signature },
        }),
      });
      if (!response.ok) {
        console.error("GitHub workflow dispatch rejected:", response.status);
        return new Response(null, { status: 502 });
      }
    } catch (error) {
      console.error("GitHub workflow dispatch unavailable:", error?.name);
      return new Response(null, { status: 502 });
    }

    return Response.json({ method: "answerCallbackQuery", callback_query_id: callback.id });
  },
};
