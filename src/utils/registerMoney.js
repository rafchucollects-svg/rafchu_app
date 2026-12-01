export const minorUnitScale = (currency) =>
  10 **
  new Intl.NumberFormat("en", { style: "currency", currency }).resolvedOptions().maximumFractionDigits;

export function minorUnits(value, currency) {
  const result = Math.round((Number(value) + Number.EPSILON) * minorUnitScale(currency));
  if (!Number.isSafeInteger(result) || result < 0) throw new Error("Enter a valid nonnegative amount.");
  return result;
}

export function readAmount(raw, currency) {
  const digits = Math.log10(minorUnitScale(currency));
  const pattern = digits ? new RegExp(`^\\d+(?:\\.\\d{1,${digits}})?$`) : /^\d+$/;
  if (!pattern.test(String(raw)))
    throw new Error(`Enter an amount in ${currency} with up to ${digits} decimal places.`);
  return minorUnits(raw, currency);
}

export function priceInput(value, currency) {
  return Number(value).toFixed(Math.log10(minorUnitScale(currency)));
}
