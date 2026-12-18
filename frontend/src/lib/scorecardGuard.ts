export interface ScorecardGeneration {
  epoch: number;
  gen: number;
}

export interface ScorecardGenerationCurrent {
  epoch: number;
  gen: number;
  contextCurrent: boolean;
}

export function isScorecardGenerationCurrent(
  expected: ScorecardGeneration,
  current: ScorecardGenerationCurrent,
): boolean {
  return (
    current.contextCurrent &&
    expected.epoch === current.epoch &&
    expected.gen === current.gen
  );
}
