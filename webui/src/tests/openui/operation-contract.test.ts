import { describe, expect, it } from "vitest";
import { openUICapability } from "../../../../packages/client-events/openui";
import { readOperations } from "../../openui/operation-contract";

const HASH = "a".repeat(64);
const OP_ID = "0".repeat(32);
const OP_ID_2 = "1".repeat(32);
const REV = "b".repeat(64);

function makeProposal(overrides: Record<string, unknown> = {}) {
  return {
    operation_id: OP_ID,
    kind: "lamp.control",
    title: "人民路 主道灯 调光至 60%",
    summary: "将人民路 12 盏主道灯调光至 60%",
    params: { street: "人民路", dimming: 60 },
    targets: [{ label: "LP-001", detail: "当前 100% -> 60%" }],
    target_count: 12,
    risk: "medium",
    warnings: ["操作将影响夜间主道照明"],
    expected_revision: REV,
    source_mode: "demo",
    created_at: 1_700_000_000,
    ...overrides,
  };
}

describe("openUICapability", () => {
  it("parses optional default_mode and smartlight capability fields", () => {
    expect(openUICapability({
      protocol: 1,
      library_hash: HASH,
      modes: ["markdown", "auto", "openui"],
      default_mode: "auto",
      smartlight: { enabled: true, source_mode: "demo", operations: true },
    })).toEqual({
      protocol: 1,
      library_hash: HASH,
      modes: ["markdown", "auto", "openui"],
      default_mode: "auto",
      smartlight: { enabled: true, source_mode: "demo", operations: true },
    });
  });

  it("ignores invalid default_mode and smartlight payloads while keeping base capability", () => {
    expect(openUICapability({
      protocol: 1,
      library_hash: HASH,
      default_mode: "invalid",
      smartlight: { enabled: "yes", source_mode: "sandbox", operations: true },
    })).toEqual({
      protocol: 1,
      library_hash: HASH,
    });
  });

  it("keeps existing capability shape unchanged when new fields are absent", () => {
    expect(openUICapability({
      protocol: 1,
      library_hash: HASH,
      form_recovery: true,
      readonly_query: true,
      session_rename: true,
    })).toEqual({
      protocol: 1,
      library_hash: HASH,
      form_recovery: true,
      readonly_query: true,
      session_rename: true,
    });
  });
});

describe("readOperations", () => {
  it("parses valid entries across statuses and orders them by created_at", () => {
    const entries = readOperations({
      [OP_ID_2]: {
        proposal: makeProposal({ operation_id: OP_ID_2, created_at: 1_700_000_010 }),
        status: "applied",
        result: {
          status: "applied",
          message: "已下发 12 盏灯",
          receipt_code: "SL-2026-001",
          executed_at: 1_700_000_020,
          affected: 12,
        },
      },
      [OP_ID]: {
        proposal: makeProposal({ operation_id: OP_ID, created_at: 1_700_000_005 }),
        status: "prepared",
        result: null,
      },
    });
    expect(entries.map((entry) => entry.proposal.operation_id)).toEqual([OP_ID, OP_ID_2]);
    expect(entries[1].result?.receipt_code).toBe("SL-2026-001");
  });

  it("drops malformed entries without hiding valid sibling entries", () => {
    const entries = readOperations({
      "not-a-hex-id": { proposal: makeProposal(), status: "prepared", result: null },
      [OP_ID_2]: { proposal: makeProposal({ operation_id: OP_ID }), status: "prepared", result: null },
      ["2".repeat(32)]: {
        proposal: makeProposal({ operation_id: "2".repeat(32), extra_field: true }),
        status: "prepared",
        result: null,
      },
      ["3".repeat(32)]: {
        proposal: makeProposal({ operation_id: "3".repeat(32) }),
        status: "applied",
        result: null,
      },
      ["4".repeat(32)]: {
        proposal: makeProposal({ operation_id: "4".repeat(32) }),
        status: "conflict",
        result: { status: "applied", message: "mismatch", receipt_code: null, executed_at: 1, affected: 0 },
      },
      ["5".repeat(32)]: {
        proposal: makeProposal({ operation_id: "5".repeat(32), targets: Array.from({ length: 21 }, (_, i) => ({ label: `L${i}`, detail: "d" })) }),
        status: "prepared",
        result: null,
      },
      [OP_ID]: {
        proposal: makeProposal({ operation_id: OP_ID }),
        status: "prepared",
        result: null,
      },
    });
    expect(entries).toHaveLength(1);
    expect(entries[0].proposal.operation_id).toBe(OP_ID);
  });

  it("returns empty array for non-object values", () => {
    expect(readOperations(null)).toEqual([]);
    expect(readOperations(undefined)).toEqual([]);
    expect(readOperations([])).toEqual([]);
    expect(readOperations("bad")).toEqual([]);
  });
});
