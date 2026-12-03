import * as http from "node:http";
import { URL } from "node:url";

export interface StudioTask {
  task_id: string;
  title: string;
  description: string;
  kind: "blender_starter_scene" | "comfyui_generation";
  status: string;
  progress: number;
  current_step: string;
  output_artifacts: string[];
  error_info: string | null;
}

export interface TaskEvent {
  created_at: string;
  event_type: string;
  message: string;
}

export interface TaskDetail {
  task: StudioTask;
  events: TaskEvent[];
}

export interface CreateTask {
  title: string;
  description: string;
  kind: StudioTask["kind"];
  positive_prompt?: string;
  negative_prompt?: string;
}

export class StudioClient {
  private readonly baseUrl: URL;

  constructor(baseUrl: string, private readonly token: string) {
    this.baseUrl = validateBaseUrl(baseUrl);
    if (!token.trim()) {
      throw new Error("The Studio API token is empty.");
    }
  }

  health(): Promise<{ status: string }> {
    return this.request("GET", "/v1/health");
  }

  listTasks(): Promise<{ tasks: StudioTask[] }> {
    return this.request("GET", "/v1/tasks");
  }

  createTask(task: CreateTask): Promise<{ task: StudioTask }> {
    return this.request("POST", "/v1/tasks", task);
  }

  getTask(taskId: string): Promise<TaskDetail> {
    return this.request("GET", `/v1/tasks/${encodeURIComponent(taskId)}`);
  }

  cancelTask(taskId: string): Promise<{ task: StudioTask }> {
    return this.request("POST", `/v1/tasks/${encodeURIComponent(taskId)}/cancel`, {});
  }

  retryTask(taskId: string): Promise<{ task: StudioTask }> {
    return this.request("POST", `/v1/tasks/${encodeURIComponent(taskId)}/retry`, {});
  }

  diagnostics(): Promise<Record<string, unknown>> {
    return this.request("GET", "/v1/diagnostics");
  }

  private request<T>(method: "GET" | "POST", path: string, body?: unknown): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      const content = body === undefined ? undefined : Buffer.from(JSON.stringify(body), "utf8");
      const request = http.request(
        new URL(path, this.baseUrl),
        {
          method,
          headers: {
            Authorization: `Bearer ${this.token}`,
            // The Studio API requires Content-Length; without it Node sends chunked bodies.
            ...(content === undefined
              ? {}
              : { "Content-Type": "application/json", "Content-Length": content.length })
          },
          timeout: 5000
        },
        (response) => {
          const chunks: Buffer[] = [];
          response.on("data", (chunk: Buffer | string) => {
            chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
          });
          response.on("end", () => {
            const text = Buffer.concat(chunks).toString("utf8");
            let payload: unknown;
            try {
              payload = text ? JSON.parse(text) : {};
            } catch {
              reject(new Error("Studio API returned invalid JSON."));
              return;
            }
            if (
              typeof response.statusCode !== "number" ||
              response.statusCode < 200 ||
              response.statusCode >= 300
            ) {
              const message =
                typeof payload === "object" &&
                payload !== null &&
                "error" in payload &&
                typeof payload.error === "string"
                  ? payload.error
                  : `Studio API request failed with HTTP ${response.statusCode ?? "unknown"}.`;
              reject(new Error(message));
              return;
            }
            resolve(payload as T);
          });
        }
      );
      request.on("timeout", () => request.destroy(new Error("Studio API request timed out.")));
      request.on("error", (error) => reject(error));
      if (content !== undefined) {
        request.write(content);
      }
      request.end();
    });
  }
}

function validateBaseUrl(value: string): URL {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error("Studio API URL must be a valid loopback HTTP URL.");
  }
  if (
    url.protocol !== "http:" ||
    (url.hostname !== "127.0.0.1" && url.hostname !== "localhost") ||
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    (url.pathname !== "/" && url.pathname !== "")
  ) {
    throw new Error("Studio API URL must be a loopback endpoint (HTTP on 127.0.0.1 or localhost).");
  }
  return url;
}
