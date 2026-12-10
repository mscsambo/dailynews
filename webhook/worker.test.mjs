import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import test from "node:test";
import worker from "./worker.mjs";

test("only authenticated private review buttons reach GitHub", async (t) => {
  const env = {
    TELEGRAM_WEBHOOK_SECRET: "test-telegram-secret-0123456789-abc",
    TELEGRAM_REVIEW_CHAT_ID: "123456",
    GITHUB_ACTIONS_TOKEN: "test-actions-token",
  };
  const callback = {
    id: "callback-id",
    data: "dailynews:fetch:v1",
    from: { id: 123456 },
    message: {
      message_id: 42,
      chat: { id: 123456, type: "private" },
      text: "Tap Fetch News Now to request a new private Khmer news draft.",
    },
  };
  const dispatch = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 204 }));
  const send = (query, secret = env.TELEGRAM_WEBHOOK_SECRET) => worker.fetch(
    new Request("https://example.com/telegram", {
      method: "POST",
      headers: { "X-Telegram-Bot-Api-Secret-Token": secret },
      body: JSON.stringify({ callback_query: query }),
    }), env,
  );

  assert.equal((await send(callback, "wrong-secret")).status, 403);
  assert.equal((await send({ ...callback, from: { id: 9999 } })).status, 204);
  assert.equal((await send({ ...callback, data: "dailynews:approve:v1" })).status, 204);
  assert.equal(dispatch.mock.callCount(), 0);

  const response = await send(callback);
  assert.deepEqual(await response.json(), { method: "answerCallbackQuery", callback_query_id: "callback-id" });
  assert.equal(dispatch.mock.callCount(), 1);
  const [url, request] = dispatch.mock.calls[0].arguments;
  assert.match(url, /mscsambo\/dailynews\/actions\/workflows\/telegram_approvals.yml\/dispatches$/);
  assert.equal(request.redirect, "manual");
  const { ref, inputs } = JSON.parse(request.body);
  assert.equal(ref, "main");
  const signed = JSON.parse(inputs.webhook_callback);
  assert.equal(signed.action, "dailynews:fetch:v1");
  assert.equal(signed.message_id, 42);
  assert.equal(signed.text, undefined);
  assert.equal(inputs.webhook_signature, createHmac("sha256", env.TELEGRAM_WEBHOOK_SECRET)
    .update(inputs.webhook_callback).digest("hex"));

  const approval = {
    ...callback,
    data: "dailynews:approve:v1",
    message: { ...callback.message, text: "🤖 ព័ត៌មានថ្មីៗអំពី AI — test draft" },
  };
  assert.equal((await send(approval)).status, 200);
  const approvalInput = JSON.parse(dispatch.mock.calls[1].arguments[1].body).inputs.webhook_callback;
  assert.equal(JSON.parse(approvalInput).action, "dailynews:approve:v1");
});
