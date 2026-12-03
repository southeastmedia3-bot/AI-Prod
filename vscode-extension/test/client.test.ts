import assert from "node:assert/strict";
import * as http from "node:http";
import { after, before, test } from "node:test";
import { StudioClient } from "../src/client";

let server: http.Server;
let baseUrl: string;

before(async () => {
  server = http.createServer((request, response) => {
    assert.equal(request.headers.authorization, "Bearer test-secret");
    response.writeHead(200, { "Content-Type": "application/json" });
    response.end(JSON.stringify({ status: "ok" }));
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address();
  if (!address || typeof address === "string") {
    throw new Error("Test HTTP server failed to bind.");
  }
  baseUrl = `http://127.0.0.1:${address.port}`;
});

after(() => {
  server.close();
});

test("StudioClient sends bearer authentication and parses the health response", async () => {
  const client = new StudioClient(baseUrl, "test-secret");
  assert.deepEqual(await client.health(), { status: "ok" });
});

test("StudioClient sends Content-Length on every POST", async () => {
  const seen: Array<[string | undefined, string]> = [];
  const recorder = http.createServer((request, response) => {
    let body = "";
    request.on("data", (chunk) => (body += chunk));
    request.on("end", () => {
      seen.push([request.headers["content-length"], body]);
      response.writeHead(200, { "Content-Type": "application/json" });
      response.end("{}");
    });
  });
  await new Promise<void>((resolve) => recorder.listen(0, "127.0.0.1", resolve));
  const address = recorder.address();
  assert.ok(address && typeof address !== "string");
  const client = new StudioClient(`http://127.0.0.1:${address.port}`, "test-secret");
  try {
    await client.createTask({ title: "é", description: "", kind: "blender_starter_scene" });
    await client.cancelTask("abc");
    await client.retryTask("abc");
  } finally {
    recorder.close();
  }
  assert.equal(seen.length, 3);
  for (const [length, body] of seen) {
    assert.equal(Number(length), Buffer.byteLength(body, "utf8"));
  }
});

test("StudioClient rejects non-loopback endpoints", () => {
  assert.throws(
    () => new StudioClient("http://example.org", "test-secret"),
    /loopback/
  );
});
