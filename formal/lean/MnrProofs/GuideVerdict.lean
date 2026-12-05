namespace MnrProofs

/-- Successful attempt indices exclude failed retries. -/
def replayEvents (expectedSteps : Nat) (successfulIndices : List Nat)
    (correctStart successfulFinish : Bool) : Bool :=
  correctStart && successfulFinish && decide (successfulIndices = List.range expectedSteps)

theorem replayEvents_iff (expectedSteps : Nat) (successfulIndices : List Nat)
    (correctStart successfulFinish : Bool) :
    replayEvents expectedSteps successfulIndices correctStart successfulFinish = true ↔
      correctStart = true ∧ successfulFinish = true ∧ successfulIndices = List.range expectedSteps := by
  simp [replayEvents, Bool.and_eq_true, and_assoc]

/-- Observations carry the procedure ID and whether its evidence was verified. -/
def guideVerdict (expected : List String) (observed : List (String × Bool))
    (strict teardown : Bool) : Bool :=
  strict && teardown && !expected.isEmpty && decide expected.Nodup &&
    decide (observed = expected.map fun id => (id, true))

/-- Acceptance requires clean teardown and a complete, ordered record. -/
theorem guideVerdict_iff (expected : List String) (observed : List (String × Bool))
    (strict teardown : Bool) :
    guideVerdict expected observed strict teardown = true ↔
      strict = true ∧ teardown = true ∧ expected ≠ [] ∧ expected.Nodup ∧
      observed = expected.map (fun id => (id, true)) := by
  simp [guideVerdict, Bool.and_eq_true, and_assoc]

/-- An accepted procedure ID has exactly one verified observation. -/
theorem acceptedProcedure (expected : List String) (observed : List (String × Bool))
    (strict teardown : Bool) (accepted : guideVerdict expected observed strict teardown = true) :
    observed.Nodup ∧ observed.map Prod.fst = expected ∧ ∀ row ∈ observed, row.2 = true := by
  obtain ⟨_, _, _, distinct, ⟨⟩⟩ := (guideVerdict_iff expected observed strict teardown).mp accepted
  constructor
  · exact List.Pairwise.map (fun id => (id, true)) (fun _ _ ne eq => ne (congrArg Prod.fst eq)) distinct
  · constructor
    · simp [List.map_map, Function.comp_def]
    · intro row member
      obtain ⟨_, _, rfl⟩ := List.mem_map.mp member
      rfl

end MnrProofs
