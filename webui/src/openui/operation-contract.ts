import { z } from "zod";

/** Python validates lengths in code points; count the same way so CJK/emoji limits agree. */
const text = (max: number) => z.string().refine((value) => [...value].length <= max);
const operationId = z.string().regex(/^[a-f0-9]{32}$/);
const timestamp = z.number().finite().nonnegative();

export const operationTargetSchema = z.object({ label: text(80), detail: text(120) }).strict();

export const operationProposalSchema = z.object({
  operation_id: operationId,
  kind: z.enum(["lamp.control", "lamp.cancel_override", "rtu.switch", "alarm.dispose"]),
  title: text(80).refine((value) => value.trim().length > 0),
  summary: text(300),
  params: z.record(z.string(), z.json()),
  targets: z.array(operationTargetSchema).max(20),
  target_count: z.number().int().nonnegative(),
  risk: z.enum(["low", "medium", "high"]),
  warnings: z.array(text(120)).max(5),
  expected_revision: z.string().regex(/^[a-f0-9]{64}$/),
  source_mode: z.enum(["live", "demo"]),
  created_at: timestamp,
}).strict();

export const operationResultSchema = z.object({
  status: z.enum(["applied", "failed", "conflict"]),
  message: text(300),
  receipt_code: text(128).nullable(),
  executed_at: timestamp,
  affected: z.number().int().nonnegative(),
}).strict();

export const operationEntrySchema = z.object({
  proposal: operationProposalSchema,
  status: z.enum(["prepared", "unknown", "applied", "failed", "conflict", "cancelled"]),
  result: operationResultSchema.nullable(),
}).strict().refine(({ status, result }) => {
  if (status === "applied") return result?.status === "applied";
  if (status === "failed" || status === "conflict") return result === null || result.status === status;
  return result === null;
});

export type OperationProposal = z.infer<typeof operationProposalSchema>;
export type OperationResult = z.infer<typeof operationResultSchema>;
export type OperationEntry = z.infer<typeof operationEntrySchema>;
export type OperationStatus = OperationEntry["status"];
export type OperationCommand = "confirm" | "cancel" | "status";

const MAX_OPERATIONS = 20;

/**
 * Reads `$operations` from snapshot state. Each entry is validated on its own so one malformed
 * proposal never hides a valid one; entries whose key disagrees with their id are dropped.
 */
export function readOperations(value: unknown): OperationEntry[] {
  if (!value || typeof value !== "object" || Array.isArray(value)) return [];
  const entries: OperationEntry[] = [];
  for (const [key, raw] of Object.entries(value as Record<string, unknown>)) {
    if (entries.length >= MAX_OPERATIONS) break;
    if (!operationId.safeParse(key).success) continue;
    const parsed = operationEntrySchema.safeParse(raw);
    if (parsed.success && parsed.data.proposal.operation_id === key) entries.push(parsed.data);
  }
  return entries.sort((left, right) => left.proposal.created_at - right.proposal.created_at);
}
