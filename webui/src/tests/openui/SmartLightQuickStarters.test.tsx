import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import manifest from "../../../../nanobot/openui/generated/chat-library.json";
import { NanobotClient } from "../../lib/nanobot-client";
import {
  SmartLightQuickStarters,
  SMARTLIGHT_STARTERS,
  useSmartLightEnabled,
} from "../../components/thread/SmartLightQuickStarters";
import { ThreadToastViewport, ToastProvider } from "../../components/ui/toast";
import { ThreadShell } from "../../components/thread/ThreadShell";
import { ClientProvider } from "../../providers/ClientProvider";
import { createStreamClient } from "../stream-client";

let currentTestLanguage = "zh-CN";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: {
      get resolvedLanguage() {
        return currentTestLanguage;
      },
      get language() {
        return currentTestLanguage;
      },
    },
  }),
}));

afterEach(() => {
  cleanup();
  localStorage.clear();
  currentTestLanguage = "zh-CN";
});

function makeConnectedClient(openui?: Record<string, unknown>) {
  const socket = {
    readyState: 1,
    onopen: null as (() => void) | null,
    onmessage: null as ((event: MessageEvent) => void) | null,
    onclose: null as (() => void) | null,
    close() {},
    send() {},
  };
  const client = new NanobotClient({
    url: "ws://fixture-starters",
    reconnect: false,
    socketFactory: () => socket as unknown as WebSocket,
  });
  client.connect();
  socket.onopen?.();
  socket.onmessage?.({
    data: JSON.stringify({ event: "ready", chat_id: "chat", client_id: "browser", ...(openui ? { openui } : {}) }),
  } as MessageEvent);
  return { client, socket };
}

describe("SmartLightQuickStarters", () => {
  it("renders all 6 starter cards with target tab hints and always sends canonical Chinese prompts even when UI locale is en", async () => {
    currentTestLanguage = "en";
    let resolveSend!: (ok: boolean) => void;
    const onSend = vi.fn(() => new Promise<boolean>((resolve) => { resolveSend = resolve; }));
    const onSelectTab = vi.fn();
    render(
      <ToastProvider>
        <ThreadToastViewport />
        <SmartLightQuickStarters onSend={onSend} onSelectTab={onSelectTab} />
      </ToastProvider>,
    );

    const buttons = screen.getAllByRole("button");
    expect(buttons).toHaveLength(6);
    expect(SMARTLIGHT_STARTERS).toHaveLength(6);
    for (const starter of SMARTLIGHT_STARTERS) {
      expect(starter.prompt).toMatch(/[\u4e00-\u9fff]/);
    }

    fireEvent.click(buttons[0]);
    fireEvent.click(buttons[0]);
    expect(onSelectTab).toHaveBeenCalledTimes(1);
    expect(onSelectTab).toHaveBeenCalledWith("briefing");
    expect(onSend).toHaveBeenCalledTimes(1);
    expect(onSend).toHaveBeenCalledWith(SMARTLIGHT_STARTERS[0].prompt);
    expect(buttons[0]).toBeDisabled();

    await act(async () => { resolveSend(true); });
    await waitFor(() => expect(buttons[0]).toBeEnabled());
  });

  it("shows a Toast notice when sending a starter prompt rejects", async () => {
    const onSend = vi.fn(() => Promise.reject(new Error("offline")));
    render(
      <ToastProvider>
        <ThreadToastViewport />
        <SmartLightQuickStarters onSend={onSend} />
      </ToastProvider>,
    );

    fireEvent.click(screen.getAllByRole("button")[1]);
    await screen.findByText("openui.smartlight.sendFailed");
  });

  it("tracks capability.smartlight.enabled on ready and clears on close", async () => {
    const { client, socket } = makeConnectedClient({
      protocol: 1,
      library_hash: manifest.library_hash,
      smartlight: { enabled: true, source_mode: "live", operations: true, canvas: true, live_control: false },
    });

    function Probe() {
      const enabled = useSmartLightEnabled(client);
      return <span data-testid="enabled">{String(enabled)}</span>;
    }

    const view = render(<Probe />);
    try {
      expect(screen.getByTestId("enabled")).toHaveTextContent("true");

      act(() => {
        socket.onclose?.();
      });
      await waitFor(() => expect(screen.getByTestId("enabled")).toHaveTextContent("false"));

      act(() => {
        socket.onmessage?.({
          data: JSON.stringify({
            event: "ready",
            chat_id: "chat",
            client_id: "browser",
            openui: { protocol: 1, library_hash: manifest.library_hash },
          }),
        } as MessageEvent);
      });
      expect(screen.getByTestId("enabled")).toHaveTextContent("false");
    } finally {
      view.unmount();
      client.close();
    }
  });

  it("renders quick starters in ThreadShell empty state only when smartlight is enabled and not temporary", async () => {
    currentTestLanguage = "en";
    const { client, receive } = createStreamClient();
    const onCreateChat = vi.fn(async () => "smartlight-chat");
    const view = render(
      <ClientProvider client={client} token="tok">
        <ThreadShell session={null} title="New chat" onToggleSidebar={() => {}} onCreateChat={onCreateChat} />
      </ClientProvider>,
    );
    try {
      expect(screen.queryByRole("navigation", { name: "openui.smartlight.startersLabel" })).toBeNull();

      act(() => {
        receive({
          event: "ready",
          chat_id: "chat",
          client_id: "browser",
          openui: {
            protocol: 1,
            library_hash: manifest.library_hash,
            modes: ["markdown", "auto", "openui"],
            default_mode: "auto",
            smartlight: { enabled: true, source_mode: "live", operations: true },
          },
        } as unknown as Parameters<typeof receive>[0]);
      });

      const nav = await screen.findByRole("navigation", { name: "openui.smartlight.startersLabel" });
      const cards = nav.querySelectorAll("button");
      expect(cards).toHaveLength(6);

      fireEvent.click(cards[0]);
      await waitFor(() => expect(onCreateChat).toHaveBeenCalledWith(
        null,
        SMARTLIGHT_STARTERS[0].prompt,
        null,
      ));

      view.rerender(
        <ClientProvider client={client} token="tok">
          <ThreadShell session={null} title="Temp" temporary onToggleSidebar={() => {}} onCreateChat={onCreateChat} />
        </ClientProvider>,
      );
      expect(screen.queryByRole("navigation", { name: "openui.smartlight.startersLabel" })).toBeNull();
    } finally {
      view.unmount();
      client.close();
    }
  });
});
