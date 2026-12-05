namespace MnrProofs

/-- Start side, Rust trial usability, and Python trial usability. -/
abbrev BenchmarkPair := Bool × Bool × Bool

def alternatingStarts : List BenchmarkPair → Bool
  | [] | [_] => true
  | first :: second :: rest => (first.1 != second.1) && alternatingStarts (second :: rest)

/-- Each adjacent pair starts on opposite sides. -/
theorem alternatingStarts_iff (pairs : List BenchmarkPair) :
    alternatingStarts pairs = true ↔
      ∀ (before suffix : List BenchmarkPair) first second,
        pairs = before ++ first :: second :: suffix → first.1 ≠ second.1 := by
  induction pairs with
  | nil => simp [alternatingStarts]
  | cons head tail ih =>
    cases tail with
    | nil =>
      simp only [alternatingStarts, true_iff]
      intro before suffix first second eq
      cases before <;> simp at eq
    | cons next rest =>
      simp only [alternatingStarts, Bool.and_eq_true, bne_iff_ne, ih]
      constructor
      · rintro ⟨different, later⟩ before suffix first second eq
        cases before with
        | nil =>
          simp only [List.nil_append, List.cons.injEq] at eq
          obtain ⟨rfl, rfl, _⟩ := eq
          exact different
        | cons _ before =>
          exact later before suffix first second (List.cons.inj eq).2
      · intro adjacent
        exact ⟨adjacent [] rest head next rfl,
          fun before suffix first second eq =>
            adjacent (head :: before) suffix first second (congrArg (head :: ·) eq)⟩

def pairedEvidenceComplete (pairs : List BenchmarkPair) (conditionsMatch warmupsVerified : Bool) :
    Bool :=
  conditionsMatch && warmupsVerified && decide (5 ≤ pairs.length) &&
    pairs.all (fun pair => pair.2.1 && pair.2.2) && alternatingStarts pairs

/-- Eligibility requires both gates, every usable pair, and alternating start sides. -/
theorem pairedEvidenceComplete_iff (pairs : List BenchmarkPair)
    (conditionsMatch warmupsVerified : Bool) :
    pairedEvidenceComplete pairs conditionsMatch warmupsVerified = true ↔
      conditionsMatch = true ∧ warmupsVerified = true ∧ 5 ≤ pairs.length ∧
      (∀ pair ∈ pairs, pair.2.1 = true ∧ pair.2.2 = true) ∧
      (∀ (before suffix : List BenchmarkPair) first second,
        pairs = before ++ first :: second :: suffix → first.1 ≠ second.1) := by
  simp [pairedEvidenceComplete, Bool.and_eq_true, List.all_eq_true, and_assoc,
    alternatingStarts_iff]

def propertyEvidenceComplete (expected : List String)
    (rows : List (String × Bool × Bool)) : Bool :=
  !expected.isEmpty && decide expected.Nodup &&
    decide (rows = expected.map fun id => (id, true, true))

/-- Property coverage requires distinct IDs and both evidence flags in expected order. -/
theorem propertyEvidenceComplete_iff (expected : List String)
    (rows : List (String × Bool × Bool)) :
    propertyEvidenceComplete expected rows = true ↔
      expected ≠ [] ∧ expected.Nodup ∧ rows = expected.map (fun id => (id, true, true)) := by
  simp [propertyEvidenceComplete, Bool.and_eq_true, and_assoc]

inductive MetricVerdict
  | inconclusive | rangesOverlap | rustBetter | pythonBetter
  deriving BEq, DecidableEq

def MetricVerdict.label : MetricVerdict → String
  | .inconclusive => "inconclusive"
  | .rangesOverlap => "ranges-overlap"
  | .rustBetter => "rust-better"
  | .pythonBetter => "python-better"

/-- For nonempty lists, the highest value on the left is below the lowest on the right. -/
def strictlyBelow (left right : List Nat) : Bool :=
  left.all fun a => right.all fun b => decide (a < b)

def metricVerdict (rust python : List Nat) (eligible profileVerified lowerIsBetter : Bool) :
    MetricVerdict :=
  if !eligible || decide (rust.length ≠ python.length) || decide (rust.length < 5) then
    .inconclusive
  else if strictlyBelow rust python then
    if !profileVerified then .inconclusive
    else if lowerIsBetter then .rustBetter else .pythonBetter
  else if strictlyBelow python rust then
    if !profileVerified then .inconclusive
    else if lowerIsBetter then .pythonBetter else .rustBetter
  else .rangesOverlap

theorem strictlyBelow_iff (left right : List Nat) :
    strictlyBelow left right = true ↔ ∀ a ∈ left, ∀ b ∈ right, a < b := by
  simp [strictlyBelow, List.all_eq_true]

/-- A directional verdict requires an eligible, equally sized sample and a verified profile.
Every observation on the reported better side strictly beats every other observation. -/
theorem directionalVerdict (rust python : List Nat) (eligible profileVerified lowerIsBetter : Bool)
    (better worse : List Nat)
    (direction :
      (better = rust ∧ worse = python ∧ metricVerdict rust python eligible profileVerified
        lowerIsBetter = .rustBetter) ∨
      (better = python ∧ worse = rust ∧ metricVerdict rust python eligible profileVerified
        lowerIsBetter = .pythonBetter)) :
    eligible = true ∧ rust.length = python.length ∧ 5 ≤ rust.length ∧ profileVerified = true ∧
    (∀ a ∈ better, ∀ b ∈ worse, if lowerIsBetter then a < b else b < a) := by
  by_cases differentLength : rust.length ≠ python.length
  · simp [metricVerdict, differentLength] at direction
  have sameLength : rust.length = python.length := Classical.not_not.mp differentLength
  by_cases tooShort : rust.length < 5
  · simp [metricVerdict, ← sameLength, tooShort] at direction
  cases rustBelow : strictlyBelow rust python <;>
    cases pythonBelow : strictlyBelow python rust <;>
    cases eligible <;> cases profileVerified <;> cases lowerIsBetter <;>
    simp [metricVerdict, ← sameLength, tooShort, rustBelow, pythonBelow] at direction
  all_goals
    obtain ⟨rfl, rfl⟩ := direction
    simp_all [strictlyBelow_iff] <;> omega

/-- An overlap verdict requires both strict comparisons to fail, regardless of the profile. -/
theorem rangesOverlap_iff (rust python : List Nat)
    (eligible profileVerified lowerIsBetter : Bool) :
    metricVerdict rust python eligible profileVerified lowerIsBetter = .rangesOverlap ↔
      eligible = true ∧ rust.length = python.length ∧ 5 ≤ rust.length ∧
      strictlyBelow rust python = false ∧ strictlyBelow python rust = false := by
  by_cases differentLength : rust.length ≠ python.length
  · simp [metricVerdict, differentLength]
  have sameLength : rust.length = python.length := Classical.not_not.mp differentLength
  by_cases tooShort : rust.length < 5
  · simp [metricVerdict, ← sameLength, tooShort, Nat.not_le.mpr tooShort]
  have longEnough : 5 ≤ rust.length := Nat.le_of_not_gt tooShort
  cases eligible <;> cases profileVerified <;> cases lowerIsBetter <;>
    cases rustBelow : strictlyBelow rust python <;>
    cases pythonBelow : strictlyBelow python rust <;>
    simp [metricVerdict, ← sameLength, tooShort, longEnough, rustBelow, pythonBelow]

def caseEvidenceComplete (eligible safetyComplete : Bool) (verdicts : List MetricVerdict) : Bool :=
  eligible && safetyComplete && !verdicts.isEmpty &&
    verdicts.all (fun verdict => decide (verdict ≠ .inconclusive))

theorem caseEvidenceComplete_iff (eligible safetyComplete : Bool) (verdicts : List MetricVerdict) :
    caseEvidenceComplete eligible safetyComplete verdicts = true ↔
      eligible = true ∧ safetyComplete = true ∧ verdicts ≠ [] ∧
      (∀ verdict ∈ verdicts, verdict ≠ .inconclusive) := by
  simp [caseEvidenceComplete, Bool.and_eq_true, List.all_eq_true, and_assoc]

end MnrProofs
