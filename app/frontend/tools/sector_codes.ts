/*
 * Offline sector precomputation for the public geometry buffer.
 * The anonymous map carries no entity names, but the Atlas/disc sector of a node is DERIVED from
 * its name and CURIE (`getSectorForNode`). Evaluating that rule here — the exact function the
 * browser runs — keeps one implementation of the partition instead of a Python port that would
 * drift. Input: JSON lines `{name, grounding, node_class}` on stdin. Output: one JSON document
 * `{sectors: {Class: [names in declaration order]}, codes: [sector name | null, ...]}`.

*/
import { getSectorForNode, SECTORS } from "../src/lib/spine";

const chunks: Buffer[] = [];
process.stdin.on("data", (chunk: Buffer) => chunks.push(chunk));
process.stdin.on("end", () => {
  const lines = Buffer.concat(chunks).toString("utf-8").split("\n").filter((line) => line.length);
  const codes = lines.map((line) => getSectorForNode(JSON.parse(line))?.sector ?? null);
  const sectors = Object.fromEntries(Object.entries(SECTORS).map(([cls, defs]) => [cls, (defs ?? []).map((d) => d.name)]));
  process.stdout.write(JSON.stringify({ sectors, codes }));
});
