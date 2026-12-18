/**
 * Pure string-based Decimal utilities.
 *
 * Monetary, quantity and percentage strings are never coerced through
 * floating-point conversion and never participate in floating-point arithmetic.
 */

const DECIMAL_RE =
  /^([+-]?)(?:(\d+)(?:\.(\d*))?|\.(\d+))(?:[eE]([+-]?\d+))?$/;

const MAX_SUPPORTED_EXPONENT = 1000;

interface ParsedDecimal {
  sign: "-" | "+" | "";
  intPart: string;
  fracPart: string;
  exponent: number;
}

function parseDecimalString(value: string): ParsedDecimal | null {
  if (typeof value !== "string") {
    return null;
  }
  const match = DECIMAL_RE.exec(value);
  if (!match) {
    return null;
  }
  const sign = (match[1] || "") as "-" | "+" | "";
  const intPart = match[2] ?? "";
  const fracPart = match[3] ?? match[4] ?? "";
  const expRaw = match[5] ?? "";
  let exponent = 0;
  if (expRaw !== "") {
    const expSign = expRaw.startsWith("-") ? -1 : 1;
    const expDigits = expRaw.replace(/^[+-]/, "");
    let magnitude = 0;
    for (const ch of expDigits) {
      if (ch < "0" || ch > "9") {
        return null;
      }
      if (magnitude <= MAX_SUPPORTED_EXPONENT) {
        magnitude = magnitude * 10 + (ch.charCodeAt(0) - 48);
      }
      if (magnitude > MAX_SUPPORTED_EXPONENT) {
        return null;
      }
    }
    exponent = expSign * magnitude;
  }
  return {
    sign,
    intPart: intPart === "" ? "0" : intPart,
    fracPart,
    exponent,
  };
}

/**
 * Validate a finite decimal string using the backend's decimal grammar.
 * Exponents outside +/-1000 are rejected as out of the client display range.
 */
export function isValidDecimalString(value: string): boolean {
  return parseDecimalString(value) !== null;
}

/**
 * Expand a decimal string to plain positional notation without rounding.
 * Returns null when the input is not a supported decimal string.
 */
function expandDecimalParts(value: string): {
  sign: "-" | "+" | "";
  intPart: string;
  fracPart: string;
  negative: boolean;
} | null {
  const parsed = parseDecimalString(value);
  if (!parsed) {
    return null;
  }
  const digits = parsed.intPart + parsed.fracPart;
  const pointIndex = parsed.intPart.length + parsed.exponent;
  let expandedInt: string;
  let expandedFrac: string;
  if (pointIndex <= 0) {
    expandedInt = "0";
    expandedFrac = "0".repeat(-pointIndex) + digits;
  } else if (pointIndex >= digits.length) {
    expandedInt = digits + "0".repeat(pointIndex - digits.length);
    expandedFrac = "";
  } else {
    expandedInt = digits.slice(0, pointIndex);
    expandedFrac = digits.slice(pointIndex);
  }
  expandedInt = expandedInt.replace(/^0+(?=\d)/, "");
  if (expandedInt === "") {
    expandedInt = "0";
  }
  const negative =
    parsed.sign === "-" && !/^0*(?:\.0*)?$/.test(expandedInt + (expandedFrac ? "." + expandedFrac : ""));
  return {
    sign: parsed.sign,
    intPart: expandedInt,
    fracPart: expandedFrac,
    negative,
  };
}

function groupIntegerDigits(intPart: string): string {
  const chunks: string[] = [];
  for (let end = intPart.length; end > 0; end -= 3) {
    chunks.unshift(intPart.slice(Math.max(0, end - 3), end));
  }
  return chunks.join(",");
}

/**
 * Losslessly format a decimal string with grouped integer digits and the
 * exact fractional precision supplied by the server. Invalid input is
 * returned unchanged rather than guessed or coerced.
 */
export function formatDecimalString(value: string): string {
  const expanded = expandDecimalParts(value);
  if (!expanded) {
    return value;
  }
  const grouped = groupIntegerDigits(expanded.intPart);
  const fraction = expanded.fracPart ? "." + expanded.fracPart : "";
  const prefix = expanded.sign === "-" ? "-" : expanded.sign === "+" ? "+" : "";
  return prefix + grouped + fraction;
}

/**
 * Format a signed delta, adding an explicit leading "+" when the server
 * omitted it for a non-negative value. Never invents a sign on invalid input.
 */
export function formatSignedDecimalString(value: string): string {
  const formatted = formatDecimalString(value);
  if (!isValidDecimalString(value)) {
    return formatted;
  }
  if (formatted.startsWith("+") || formatted.startsWith("-")) {
    return formatted;
  }
  return "+" + formatted;
}

interface ScaledParts {
  sign: -1 | 0 | 1;
  digits: bigint;
  scale: number;
}

function toScaledParts(value: string): ScaledParts | null {
  const parsed = parseDecimalString(value);
  if (!parsed) {
    return null;
  }
  const rawDigits = (parsed.intPart + parsed.fracPart).replace(/^0+/, "");
  const digits = rawDigits === "" ? 0n : BigInt(rawDigits);
  if (digits === 0n) {
    return { sign: 0, digits: 0n, scale: 0 };
  }
  const scale = parsed.fracPart.length - parsed.exponent;
  if (Math.abs(scale) > MAX_SUPPORTED_EXPONENT * 2) {
    return null;
  }
  return {
    sign: parsed.sign === "-" ? -1 : 1,
    digits,
    scale,
  };
}

/**
 * Compare two decimal strings exactly using BigInt-scaled comparison.
 * Returns -1 when a < b, 0 when equal, and 1 when a > b.
 */
export function compareDecimalStrings(a: string, b: string): -1 | 0 | 1 {
  const left = toScaledParts(a);
  const right = toScaledParts(b);
  if (!left || !right) {
    throw new Error("compareDecimalStrings requires finite decimal strings");
  }
  if (left.sign === 0 && right.sign === 0) {
    return 0;
  }
  if (left.sign !== right.sign) {
    return left.sign < right.sign ? -1 : 1;
  }
  const leftAbs = left.digits;
  const rightAbs = right.digits;
  let magnitudeResult: -1 | 0 | 1;
  if (left.scale === right.scale) {
    magnitudeResult = leftAbs === rightAbs ? 0 : leftAbs < rightAbs ? -1 : 1;
  } else if (left.scale > right.scale) {
    const scaledRight = rightAbs * 10n ** BigInt(left.scale - right.scale);
    magnitudeResult = leftAbs === scaledRight ? 0 : leftAbs < scaledRight ? -1 : 1;
  } else {
    const scaledLeft = leftAbs * 10n ** BigInt(right.scale - left.scale);
    magnitudeResult = scaledLeft === rightAbs ? 0 : scaledLeft < rightAbs ? -1 : 1;
  }
  if (left.sign === -1) {
    return magnitudeResult === 0 ? 0 : magnitudeResult === 1 ? -1 : 1;
  }
  return magnitudeResult;
}

/**
 * Mirror the backend `MoneyString` contract without floating-point conversion:
 * a finite decimal string with at most 4 fractional digits and an absolute
 * value below 10^14 (Numeric(18, 4)).
 */
export function isValidMoneyString(value: string): boolean {
  const parsed = parseDecimalString(value);
  if (!parsed) {
    return false;
  }
  const tupleExponent = parsed.exponent - parsed.fracPart.length;
  if (tupleExponent < -4) {
    return false;
  }
  const digits = (parsed.intPart + parsed.fracPart).replace(/^0+/, "");
  if (digits === "") {
    return true;
  }
  return digits.length + tupleExponent <= 14;
}

/** Return true when the input is a plain non-negative money input (<= 4 decimals). */
export function isNonNegativeMoneyInput(value: string): boolean {
  return /^\d+(?:\.\d{1,4})?$/.test(value);
}

/** Return true when the input is a strictly positive money input (<= 4 decimals). */
export function isPositiveMoneyInput(value: string): boolean {
  return isNonNegativeMoneyInput(value) && compareDecimalStrings(value, "0") > 0;
}

/** Human-facing decimal place validation that never converts to a float. */
export function maxDecimalPlaces(value: string): number | null {
  const parsed = parseDecimalString(value);
  if (!parsed) {
    return null;
  }
  let fracLength = parsed.fracPart.length;
  if (parsed.exponent >= 0) {
    fracLength = Math.max(0, fracLength - parsed.exponent);
  } else {
    fracLength = fracLength + -parsed.exponent;
  }
  return fracLength;
}
