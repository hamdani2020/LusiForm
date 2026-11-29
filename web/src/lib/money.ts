/**
 * Formatting for figures the API sends as decimal strings. The API does all the arithmetic; this
 * only adds separators and trims zeros for display, and never computes a figure.
 */

function group(integer: string): string {
  return integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/** "204.2000000000" -> "$204.20": cents, rounded half up, for totals and line costs. */
export function usd(value: string): string {
  const [whole, fraction = ""] = value.split(".");
  const tenths = BigInt(whole + (fraction + "000").slice(0, 3)); // cents plus one digit
  const cents = tenths / 10n + (tenths % 10n >= 5n ? 1n : 0n);
  const text = cents.toString().padStart(3, "0");
  return `$${group(text.slice(0, -2))}.${text.slice(-2)}`;
}

/** "0.0404800000" -> "$0.04048": a unit price, at least cents, trailing zeros trimmed. */
export function unitPrice(value: string): string {
  const [whole, fraction = ""] = value.split(".");
  const trimmed = fraction.replace(/0+$/, "").padEnd(2, "0");
  return `$${group(whole)}.${trimmed}`;
}

/** "1460.0000000000" -> "1,460"; "2.8610229492" -> "2.861". At most four decimals. */
export function quantity(value: string): string {
  const [whole, fraction = ""] = value.split(".");
  const kept = fraction.slice(0, 4).replace(/0+$/, "");
  return kept ? `${group(whole)}.${kept}` : group(whole);
}

/** Whole-number text with separators, for assumptions: 12500000 -> "12,500,000". */
export function groupedInteger(value: number): string {
  return group(String(value));
}
