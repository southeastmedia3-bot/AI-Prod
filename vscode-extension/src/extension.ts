import * as vscode from "vscode";
import { CreateTask, StudioClient, StudioTask } from "./client";

const TOKEN_SECRET_KEY = "aiProductionStudio.apiToken";
const FINAL_STATUSES = new Set(["completed", "failed", "cancelled"]);

interface TaskKindOption extends vscode.QuickPickItem {
  taskKind: "blender_starter_scene" | "comfyui_generation";
}

export function activate(context: vscode.ExtensionContext): void {
  const output = vscode.window.createOutputChannel("AI Production Studio");
  context.subscriptions.push(output);
  context.subscriptions.push(
    vscode.commands.registerCommand("aiProductionStudio.connect", () =>
      configureConnection(context)
    ),
    vscode.commands.registerCommand("aiProductionStudio.submitTask", () =>
      submitTask(context, output)
    ),
    vscode.commands.registerCommand("aiProductionStudio.watchTask", () =>
      watchTask(context, output)
    ),
    vscode.commands.registerCommand("aiProductionStudio.cancelTask", () =>
      cancelTask(context, output)
    ),
    vscode.commands.registerCommand("aiProductionStudio.openArtifacts", () =>
      openArtifacts(context, output)
    ),
    vscode.commands.registerCommand("aiProductionStudio.reviewScripts", reviewScripts),
    vscode.commands.registerCommand("aiProductionStudio.showDiagnostics", () =>
      showDiagnostics(context, output)
    )
  );
}

export function deactivate(): void {}

async function configureConnection(context: vscode.ExtensionContext): Promise<void> {
  const input = await vscode.window.showInputBox({
    title: "AI Production Studio API token",
    prompt: "Copy the token from the running desktop app; it will be stored in VS Code SecretStorage.",
    password: true,
    ignoreFocusOut: true
  });
  if (input === undefined) {
    return;
  }
  if (!input.trim()) {
    throw new Error("The Studio API token cannot be empty.");
  }
  await context.secrets.store(TOKEN_SECRET_KEY, input.trim());
  const client = await createClient(context);
  const health = await client.health();
  vscode.window.showInformationMessage(`Connected to AI Production Studio (${health.status}).`);
}

async function submitTask(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  const title = await vscode.window.showInputBox({
    title: "Production task",
    prompt: "Short task title",
    validateInput: (value) => (value.trim() ? undefined : "A title is required.")
  });
  if (!title) {
    return;
  }
  const kindLabel = await vscode.window.showQuickPick<TaskKindOption>(
    [
      { label: "Blender starter scene", taskKind: "blender_starter_scene" },
      { label: "ComfyUI image generation", taskKind: "comfyui_generation" }
    ],
    { title: "Choose the task operation" }
  );
  if (!kindLabel) {
    return;
  }
  const description = await vscode.window.showInputBox({
    title: "Task brief",
    prompt: "Describe the production task",
    value: title
  });
  if (description === undefined) {
    return;
  }
  const payload: CreateTask = {
    title: title.trim(),
    description: description.trim(),
    kind: kindLabel.taskKind
  };
  if (kindLabel.taskKind === "comfyui_generation") {
    const positive = await vscode.window.showInputBox({
      title: "Positive prompt",
      prompt: "Describe the image to generate",
      validateInput: (value) => (value.trim() ? undefined : "A positive prompt is required.")
    });
    if (!positive) {
      return;
    }
    const negative = await vscode.window.showInputBox({
      title: "Negative prompt",
      prompt: "Optional prompt for concepts to avoid"
    });
    if (negative === undefined) {
      return;
    }
    payload.positive_prompt = positive.trim();
    payload.negative_prompt = negative.trim();
  }
  try {
    const response = await (await createClient(context)).createTask(payload);
    output.appendLine(`Submitted ${response.task.task_id}: ${response.task.title}`);
    vscode.window.showInformationMessage(`Submitted task ${response.task.task_id}.`);
  } catch (error) {
    reportError(output, "Task submission failed", error);
  }
}

async function watchTask(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  try {
    const client = await createClient(context);
    const response = await client.listTasks();
    const selected = await chooseTask(response.tasks, "Choose a task to watch");
    if (!selected) {
      return;
    }
    const configuredInterval = vscode.workspace
      .getConfiguration("aiProductionStudio")
      .get<number>("pollIntervalMs", 1500);
    const interval = Math.max(500, Math.min(60_000, configuredInterval));
    let cancellationRequested = false;
    await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Notification,
        title: `Watching ${selected.title}`,
        cancellable: true
      },
      async (progress, token) => {
        token.onCancellationRequested(() => {
          cancellationRequested = true;
        });
        while (!cancellationRequested) {
          const detail = await client.getTask(selected.task_id);
          const task = detail.task;
          progress.report({
            message: `${task.status} — ${task.current_step}`
          });
          output.appendLine(
            `${new Date().toISOString()} ${task.task_id} ${task.status} ${task.progress}% ${task.current_step}`
          );
          if (FINAL_STATUSES.has(task.status)) {
            if (task.status === "completed") {
              vscode.window.showInformationMessage(`Task ${task.task_id} completed.`);
            } else {
              vscode.window.showWarningMessage(
                `Task ${task.task_id} ${task.status}: ${task.error_info ?? task.current_step}`
              );
            }
            return;
          }
          await delay(interval);
        }
        await client.cancelTask(selected.task_id);
        vscode.window.showInformationMessage(`Cancellation requested for ${selected.task_id}.`);
      }
    );
  } catch (error) {
    reportError(output, "Task monitoring failed", error);
  }
}

async function cancelTask(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  try {
    const client = await createClient(context);
    const response = await client.listTasks();
    const selected = await chooseTask(
      response.tasks.filter((task) => !FINAL_STATUSES.has(task.status)),
      "Choose a task to cancel"
    );
    if (!selected) {
      return;
    }
    const result = await client.cancelTask(selected.task_id);
    vscode.window.showInformationMessage(
      `Cancellation requested for ${result.task.task_id} (${result.task.status}).`
    );
  } catch (error) {
    reportError(output, "Task cancellation failed", error);
  }
}

async function openArtifacts(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  try {
    const client = await createClient(context);
    const response = await client.listTasks();
    const selected = await chooseTask(response.tasks, "Choose a task's artifacts");
    if (!selected) {
      return;
    }
    const detail = await client.getTask(selected.task_id);
    if (!detail.task.output_artifacts.length) {
      vscode.window.showInformationMessage("This task has no registered output artifacts yet.");
      return;
    }
    const artifact = await vscode.window.showQuickPick(detail.task.output_artifacts, {
      title: `Artifacts for ${detail.task.title}`
    });
    if (!artifact) {
      return;
    }
    const uri = vscode.Uri.file(artifact);
    await vscode.workspace.fs.stat(uri);
    await vscode.commands.executeCommand("vscode.open", uri);
  } catch (error) {
    reportError(output, "Could not open task artifact", error);
  }
}

async function reviewScripts(): Promise<void> {
  const files = await vscode.window.showOpenDialog({
    canSelectFiles: true,
    canSelectFolders: false,
    canSelectMany: true,
    openLabel: "Compare scripts",
    filters: { "Script files": ["py", "js", "ts", "json", "txt"] }
  });
  if (!files || files.length !== 2) {
    if (files?.length === 1) {
      vscode.window.showWarningMessage("Select exactly two scripts to compare.");
    }
    return;
  }
  await vscode.commands.executeCommand(
    "vscode.diff",
    files[0],
    files[1],
    `Script review: ${files[0].fsPath.split(/[\\/]/).pop()} vs ${files[1].fsPath.split(/[\\/]/).pop()}`
  );
}

async function showDiagnostics(
  context: vscode.ExtensionContext,
  output: vscode.OutputChannel
): Promise<void> {
  try {
    const diagnostics = await (await createClient(context)).diagnostics();
    output.appendLine(JSON.stringify(diagnostics, null, 2));
    output.show(true);
  } catch (error) {
    reportError(output, "Connection diagnostics failed", error);
  }
}

async function createClient(context: vscode.ExtensionContext): Promise<StudioClient> {
  const token = await context.secrets.get(TOKEN_SECRET_KEY);
  if (!token) {
    throw new Error("Configure the connection first using AI Production Studio: Configure Connection.");
  }
  const baseUrl = vscode.workspace
    .getConfiguration("aiProductionStudio")
    .get<string>("apiBaseUrl", "http://127.0.0.1:8765");
  return new StudioClient(baseUrl, token);
}

async function chooseTask(
  tasks: StudioTask[],
  title: string
): Promise<StudioTask | undefined> {
  return vscode.window.showQuickPick(
    tasks.map((task) => ({
      label: `${task.title} — ${task.status} (${task.progress}%)`,
      description: task.task_id,
      task
    })),
    { title }
  ).then((selection) => selection?.task);
}

function reportError(
  output: vscode.OutputChannel,
  label: string,
  error: unknown
): void {
  const detail = error instanceof Error ? error.message : String(error);
  output.appendLine(`${label}: ${detail}`);
  vscode.window.showErrorMessage(`${label}: ${detail}`);
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}
