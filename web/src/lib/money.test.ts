import { describe, expect, it } from "vitest";

import { groupedInteger, quantity, unitPrice, usd } from "./money";

describe("usd", () => {
  it.each([
    ["204.2000000000", "$204.20"],
    ["2450.4", "$2,450.40"],
    ["0", "$0.00"],
    ["0.004", "$0.00"],
    ["0.005", "$0.01"],
    ["1.995", "$2.00"],
    ["1234567.894", "$1,234,567.89"],
    ["99.999", "$100.00"],
    ["5", "$5.00"],
  ])("%s -> %s", (input, expected) => {
    expect(usd(input)).toBe(expected);
  });
});

describe("unitPrice", () => {
  it.each([
    ["0.0404800000", "$0.04048"],
    ["0.5000000000", "$0.50"],
    ["1.0000000000", "$1.00"],
    ["0.0000166667", "$0.0000166667"],
    ["1234.5", "$1,234.50"],
  ])("%s -> %s", (input, expected) => {
    expect(unitPrice(input)).toBe(expected);
  });
});

describe("quantity", () => {
  it.each([
    ["1460.0000000000", "1,460"],
    ["2.8610229492", "2.861"],
    ["365", "365"],
    ["0.0456621004", "0.0456"],
    ["100.0000", "100"],
  ])("%s -> %s", (input, expected) => {
    expect(quantity(input)).toBe(expected);
  });
});

it("groups integers", () => {
  expect(groupedInteger(12500000)).toBe("12,500,000");
  expect(groupedInteger(730)).toBe("730");
});
