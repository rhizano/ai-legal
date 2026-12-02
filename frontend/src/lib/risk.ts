/** Map a backend Risk_Classification to a CSS badge class and a readable label. */

export function riskClass(risk: string): string {
  if (risk === "Red_Flag") return "risk-red";
  if (risk === "Yellow_Flag") return "risk-yellow";
  if (risk === "Green_Flag") return "risk-green";
  return "risk-unknown";
}

export function riskLabel(risk: string): string {
  switch (risk) {
    case "Red_Flag":
      return "Red Flag";
    case "Yellow_Flag":
      return "Yellow Flag";
    case "Green_Flag":
      return "Green Flag";
    default:
      return risk;
  }
}
