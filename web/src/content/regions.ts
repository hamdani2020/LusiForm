import intakeSchema from "@/generated/intake.schema.json";

const REGION_NAMES: Record<string, string> = {
  "us-east-1": "N. Virginia",
  "us-west-2": "Oregon",
  "eu-west-1": "Ireland",
};

/** Supported regions come from the API's exported intake schema, so there is one list. */
export const REGIONS: string[] = (intakeSchema.properties.region as { enum: string[] }).enum;

export function regionLabel(region: string): string {
  const name = REGION_NAMES[region];
  return name ? `${region} (${name})` : region;
}
