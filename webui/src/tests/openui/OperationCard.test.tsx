import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import manifest from "../../../../nanobot/openui/generated/chat-library.json";
import { NanobotClient } from "../../lib/nanobot-client";
import { ClientProvider } from "../../providers/ClientProvider";
import { useNanobotStream } from "../../hooks/useNanobotStream";
import { OpenUIChatProvider, OpenUIControls, OpenUIMessage } from "../../openui/OpenUIChat";
import { ThreadToastViewport, ToastProvider } from "../../components/ui/toast";
import type { UiSnapshot } from "../../openui/snapshot";
import type { UIMessage } from "../../lib/types";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

afterEach(() => {
  cleanup();
  localStorage.clear();
});

const OP_ID = "a".repeat(32);
const REV = "b".repeat(64);
const baseCapability = {
  protocol: 1,
  library_hash: manifest.library_hash,
  modes: ["markdown", "auto", "openui"],
  default_mode: "auto",
  smartlight: { enabled: true, source_mode: "demo", operations: true },
};
const message: UIMessage = {
  id: "answer",
  role: "assistant",
  content: "已生成控灯预览单，请在下方卡片确认。",
  createdAt: 1,
  turnId: "turn-1",
  turnSeq: 7,
  turnPhase: "answer",
};

function makeProposal(overrides: Record<string, unknown> = {}) {
  return {
    operation_id: OP_ID,
    kind: "lamp.control",
    title: "人民路 主道灯 调光至 60%",
    summary: "将人民路 25 盏主道灯调光至 60%",
    params: { street: "人民路", dimming: 60 },
    targets: [
      { label: "LP-001", detail: "100% -> 60%" },
      { label: "LP-002", detail: "100% -> 60%" },
    ],
    target_count: 25,
    risk: "high",
    warnings: ["高风险：批量调光影响主干道照明", "1 盏离线灯杆不会立即生效"],
    expected_revision: REV,
    source_mode: "live",
    created_at: 1_700_000_000,
    ...overrides,
  };
}

function makeSnapshot(operations: Record<string, unknown>): UiSnapshot {
  return {
    schema_version: 1,
    chat_id: "chat",
    session_generation: "generation",
    turn_id: "turn-1",
    anchor_seq: 7,
    block_id: "block",
    revision: 1,
    seq: 3,
    status: "complete",
    library_hash: manifest.library_hash,
    source: 'root = Panel([heading])\nheading = Text("操作预览已准备")\n',
    state: { $operations: operations } as UiSnapshot["state"],
    state_version: 1,
  };
}

function setup({
  capability = baseCapability,
  snapshot = makeSnapshot({ [OP_ID]: { proposal: makeProposal(), status: "prepared", result: null } }),
  onOperation,
}: {
  capability?: Record<string, unknown>;
  snapshot?: UiSnapshot;
  onOperation?: (
    frame: { request_id: string; payload: Record<string, unknown> },
    current: UiSnapshot,
    reply: (response: Record<string, unknown>) => void,
    setSaved: (next: UiSnapshot) => void,
  ) => void;
} = {}) {
  const frames: Record<string, unknown>[] = [];
  let saved = snapshot;
  const socket = {
    readyState: 1,
    onopen: null as (() => void) | null,
    onmessage: null as ((event: MessageEvent) => void) | null,
    onclose: null as (() => void) | null,
    close() {},
    send(raw: string) {
      const frame = JSON.parse(raw);
      frames.push(frame);
      queueMicrotask(() => {
        if (frame.type !== "webui_request") return;
        const reply = (response: Record<string, unknown>) => {
          socket.onmessage?.({ data: JSON.stringify(response) } as MessageEvent);
        };
        if (frame.action === "openui.subscribe") {
          reply({
            event: "webui_response",
            ok: true,
            request_id: frame.request_id,
            result: {
              capability,
              session_generation: saved.session_generation,
              blocks: frame.payload.turn_ids?.includes(saved.turn_id) ? [saved] : [],
            },
          });
          return;
        }
        if (frame.action === "openui.operation") {
          if (onOperation) {
            onOperation(frame, saved, reply, (next) => { saved = next; });
            return;
          }
          const entries = (saved.state.$operations ?? {}) as Record<string, Record<string, unknown>>;
          const opId = frame.payload.operation_id as string;
          const entry = entries[opId];
          const command = frame.payload.operation as string;
          const updatedEntry = command === "confirm"
            ? {
                ...entry,
                status: "applied",
                result: {
                  status: "applied",
                  message: "已成功下发调光指令",
                  receipt_code: "SL-OK-99",
                  executed_at: 1_700_000_050,
                  affected: 25,
                },
              }
            : command === "cancel"
              ? { ...entry, status: "cancelled", result: null }
              : entry;
          saved = {
            ...saved,
            state_version: saved.state_version + 1,
            state: { ...saved.state, $operations: { ...entries, [opId]: updatedEntry } } as UiSnapshot["state"],
          };
          reply({
            event: "webui_response",
            ok: true,
            request_id: frame.request_id,
            result: { snapshot: saved },
          });
        }
      });
    },
  };
  const client = new NanobotClient({
    url: "ws://fixture-smartlight",
    reconnect: false,
    socketFactory: () => socket as unknown as WebSocket,
  });
  client.connect();
  socket.onopen?.();
  socket.onmessage?.({
    data: JSON.stringify({ event: "ready", chat_id: "chat", client_id: "browser", openui: capability }),
  } as MessageEvent);

  function Thread() {
    const { send, messages } = useNanobotStream("chat", [message]);
    return (
      <ToastProvider>
        <ThreadToastViewport />
        <OpenUIChatProvider client={client} chatId="chat" messages={messages} send={send}>
          <OpenUIControls />
          <OpenUIMessage message={message}>
            <p data-testid="native-answer">{message.content}</p>
          </OpenUIMessage>
        </OpenUIChatProvider>
      </ToastProvider>
    );
  }

  return {
    client,
    socket,
    frames,
    mount: () => render(<ClientProvider client={client} token="tok"><Thread /></ClientProvider>),
  };
}

describe("OperationCard and default mode", () => {
  it("renders proposal details, enforces two-step double-click-safe confirm, and displays applied receipt", async () => {
    const fixture = setup();
    const view = fixture.mount();
    try {
      const card = await screen.findByRole("region", { name: /人民路 主道灯 调光至 60%/ });
      expect(within(card).getByText("将人民路 25 盏主道灯调光至 60%")).toBeInTheDocument();
      expect(within(card).getByText("openui.operation.risk.high")).toBeInTheDocument();
      expect(within(card).getByText("openui.operation.sourceLive")).toBeInTheDocument();
      expect(within(card).getByText("高风险：批量调光影响主干道照明")).toBeInTheDocument();
      expect(within(card).getByText("LP-001")).toBeInTheDocument();
      expect(within(card).getByText('openui.operation.moreTargets:{"count":23}')).toBeInTheDocument();

      // Step 1 opens deliberate review without dispatching a request.
      fireEvent.click(within(card).getByRole("button", { name: "openui.operation.confirm" }));
      expect(fixture.frames.filter((f) => f.action === "openui.operation")).toHaveLength(0);

      // A double-click event (detail > 1) on the final button must not trigger execution.
      const finalBtn = within(card).getByRole("button", { name: "openui.operation.confirmFinal" });
      fireEvent.click(finalBtn, { detail: 2 });
      expect(fixture.frames.filter((f) => f.action === "openui.operation")).toHaveLength(0);

      // Deliberate single click dispatches exactly once.
      fireEvent.click(finalBtn, { detail: 1 });
      fireEvent.click(finalBtn, { detail: 1 });

      await within(card).findByText('openui.operation.appliedReceipt:{"count":25}');
      expect(within(card).getByText("已成功下发调光指令")).toBeInTheDocument();
      expect(within(card).getByText('openui.operation.receiptCode:{"code":"SL-OK-99"}')).toBeInTheDocument();

      const opFrames = fixture.frames.filter((f) => f.action === "openui.operation");
      expect(opFrames).toHaveLength(1);
      expect(opFrames[0].payload).toEqual({
        chat_id: "chat",
        session_generation: "generation",
        block_id: "block",
        revision: 1,
        operation_id: OP_ID,
        operation: "confirm",
      });
    } finally {
      view.unmount();
      fixture.client.close();
    }
  });

  it("cancels a prepared operation and renders the cancelled state", async () => {
    const fixture = setup();
    const view = fixture.mount();
    try {
      const card = await screen.findByRole("region", { name: /人民路 主道灯 调光至 60%/ });
      fireEvent.click(within(card).getByRole("button", { name: "openui.operation.cancel" }));
      await within(card).findByText("openui.operation.cancelledHint");
      expect(fixture.frames.find((f) => f.action === "openui.operation")?.payload).toMatchObject({
        operation_id: OP_ID,
        operation: "cancel",
      });
    } finally {
      view.unmount();
      fixture.client.close();
    }
  });

  it("moves to unknown with Toast error on confirm failure and resolves via status check", async () => {
    let calls = 0;
    const fixture = setup({
      onOperation(frame, current, reply, setSaved) {
        calls += 1;
        if (calls === 1) {
          reply({
            event: "webui_response",
            ok: false,
            request_id: frame.request_id,
            status: 503,
            message: "Timeout",
          });
          return;
        }
        const entries = (current.state.$operations ?? {}) as Record<string, Record<string, unknown>>;
        const next: UiSnapshot = {
          ...current,
          state_version: current.state_version + 1,
          state: {
            ...current.state,
            $operations: {
              ...entries,
              [OP_ID]: {
                ...entries[OP_ID],
                status: "conflict",
                result: {
                  status: "conflict",
                  message: "设备状态已变化",
                  receipt_code: null,
                  executed_at: 1_700_000_060,
                  affected: 0,
                },
              },
            },
          } as UiSnapshot["state"],
        };
        setSaved(next);
        reply({ event: "webui_response", ok: true, request_id: frame.request_id, result: { snapshot: next } });
      },
    });
    const view = fixture.mount();
    try {
      const card = await screen.findByRole("region", { name: /人民路 主道灯 调光至 60%/ });
      fireEvent.click(within(card).getByRole("button", { name: "openui.operation.confirm" }));
      fireEvent.click(within(card).getByRole("button", { name: "openui.operation.confirmFinal" }), { detail: 1 });

      // Must show Toast notice and switch to unknown with query button (never re-offering confirm).
      await screen.findByText("openui.operation.confirmUncertain");
      expect(within(card).queryByRole("button", { name: "openui.operation.confirm" })).toBeNull();
      const queryBtn = within(card).getByRole("button", { name: "openui.operation.queryStatus" });
      fireEvent.click(queryBtn);

      await within(card).findByText("openui.operation.conflictHint");
      expect(within(card).getByText("设备状态已变化")).toBeInTheDocument();
      expect(fixture.frames.filter((f) => f.action === "openui.operation").map((f) => (f.payload as { operation: string }).operation))
        .toEqual(["confirm", "status"]);
    } finally {
      view.unmount();
      fixture.client.close();
    }
  });

  it("updates unknown state when a live openui.snapshot broadcast arrives", async () => {
    const snapshot = makeSnapshot({
      [OP_ID]: { proposal: makeProposal({ source_mode: "demo" }), status: "unknown", result: null },
      "bad-id": { proposal: { broken: true }, status: "prepared", result: null },
    });
    const fixture = setup({ snapshot });
    const view = fixture.mount();
    try {
      const card = await screen.findByRole("region", { name: /人民路 主道灯 调光至 60%/ });
      expect(within(card).getByText("openui.operation.sourceDemo")).toBeInTheDocument();
      expect(within(card).getByRole("button", { name: "openui.operation.queryStatus" })).toBeInTheDocument();

      act(() => {
        fixture.socket.onmessage?.({
          data: JSON.stringify({
            event: "openui.snapshot",
            chat_id: "chat",
            snapshot: {
              ...snapshot,
              state_version: 2,
              state: {
                $operations: {
                  [OP_ID]: {
                    proposal: makeProposal({ source_mode: "demo" }),
                    status: "failed",
                    result: {
                      status: "failed",
                      message: "网关拒绝执行",
                      receipt_code: "ERR-403",
                      executed_at: 1_700_000_070,
                      affected: 0,
                    },
                  },
                },
              },
            },
          }),
        } as MessageEvent);
      });

      await within(card).findByText("openui.operation.failedHint");
      expect(within(card).getByText("网关拒绝执行")).toBeInTheDocument();
    } finally {
      view.unmount();
      fixture.client.close();
    }
  });

  it("uses capability.default_mode when no stored preference exists and preserves explicit choice", async () => {
    const fixture = setup();
    const view = fixture.mount();
    try {
      const select = await screen.findByRole("combobox", { name: "openui.enable" });
      expect(select).toHaveValue("auto");
      expect(fixture.client.getOpenUIMode("chat")).toBe("auto");

      fireEvent.change(select, { target: { value: "markdown" } });
      await waitFor(() => expect(select).toHaveValue("markdown"));
      expect(fixture.client.getOpenUIMode("chat")).toBe("markdown");
    } finally {
      view.unmount();
      fixture.client.close();
    }
  });

  it("keeps markdown default when capability omits default_mode", async () => {
    const fixture = setup({
      capability: { protocol: 1, library_hash: manifest.library_hash, modes: ["markdown", "auto", "openui"] },
    });
    const view = fixture.mount();
    try {
      const select = await screen.findByRole("combobox", { name: "openui.enable" });
      expect(select).toHaveValue("markdown");
      expect(fixture.client.getOpenUIMode("chat")).toBe("markdown");
    } finally {
      view.unmount();
      fixture.client.close();
    }
  });

  it("subscribes and inherits capability.default_mode on newChat without clobbering unset preference", async () => {
    const frames: Record<string, unknown>[] = [];
    const socket = {
      readyState: 1,
      onopen: null as (() => void) | null,
      onmessage: null as ((event: MessageEvent) => void) | null,
      onclose: null as (() => void) | null,
      close() {},
      send(raw: string) {
        const frame = JSON.parse(raw);
        frames.push(frame);
        queueMicrotask(() => {
          if (frame.type === "new_chat") {
            socket.onmessage?.({
              data: JSON.stringify({ event: "attached", chat_id: "chat-new", request_id: frame.request_id }),
            } as MessageEvent);
          } else if (frame.type === "webui_request" && frame.action === "openui.subscribe") {
            socket.onmessage?.({
              data: JSON.stringify({
                event: "webui_response",
                ok: true,
                request_id: frame.request_id,
                result: { capability: baseCapability, session_generation: "gen-new", blocks: [] },
              }),
            } as MessageEvent);
          }
        });
      },
    };
    const client = new NanobotClient({
      url: "ws://fixture-newchat",
      reconnect: false,
      socketFactory: () => socket as unknown as WebSocket,
    });
    client.connect();
    socket.onopen?.();
    socket.onmessage?.({
      data: JSON.stringify({ event: "ready", chat_id: "chat", client_id: "browser", openui: baseCapability }),
    } as MessageEvent);
    try {
      client.setOpenUIActive(null, true);
      expect(client.getOpenUIMode(null)).toBe("auto");
      const created = await client.newChat();
      expect(created).toBe("chat-new");
      expect(frames.some((frame) => frame.action === "openui.subscribe"
        && (frame.payload as { chat_id?: string }).chat_id === "chat-new")).toBe(true);
      expect(client.getOpenUIMode("chat-new")).toBe("auto");

      client.sendMessage("chat-new", "今晚运行总览");
      const sent = frames.find((frame) => frame.type === "message" && frame.chat_id === "chat-new");
      expect(sent).toMatchObject({ ui_mode: "auto", content: "今晚运行总览" });
    } finally {
      client.close();
    }
  });
});
