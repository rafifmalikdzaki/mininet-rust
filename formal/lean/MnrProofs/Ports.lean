import Lean

namespace MnrProofs

abbrev Node := String
abbrev Port := Nat

structure Binding where
  node : Node
  port : Port
  peer : Node
  peerPort : Port

abbrev Ports := List Binding

/-- Every binding has its reverse in the table. -/
def reciprocal (p : Ports) : Prop :=
  ∀ b, b ∈ p → ⟨b.peer, b.peerPort, b.node, b.port⟩ ∈ p

/-- Insert-only port table. Conflicts are excluded by the caller contract. -/
def addPort (p : Ports) (src dst : Node) (sport dport : Port) : Ports :=
  ⟨src, sport, dst, dport⟩ :: ⟨dst, dport, src, sport⟩ :: p

/-- Boolean membership used by the allocator model. -/
def mem (x : Port) : List Port → Bool
  | [] => false
  | y :: ys => (x == y) || mem x ys

theorem mem_true_iff (x : Port) (xs : List Port) :
    mem x xs = true ↔ x ∈ xs := by
  induction xs with
  | nil => simp [mem]
  | cons y ys ih =>
      simp [mem, ih]

/-- Largest port in a finite list; zero for an empty list. -/
def maxPort : List Port → Port
  | [] => 0
  | p :: ps => max p (maxPort ps)

theorem maxPort_ge_of_mem {p : Port} {ps : List Port} (h : p ∈ ps) :
    p ≤ maxPort ps := by
  induction ps with
  | nil => cases h
  | cons q qs ih =>
      simp only [maxPort] at h ⊢
      rcases List.mem_cons.mp h with h | h
      · rw [h]
        exact Nat.le_max_left _ _
      · exact Nat.le_trans (ih h) (Nat.le_max_right _ _)

/-- Scan from `start` for at most `fuel` steps. -/
def nextFreeAux (occupied : List Port) : Nat → Port → Port
  | 0, start => start
  | fuel + 1, start =>
      if mem start occupied then
        nextFreeAux occupied fuel (start + 1)
      else
        start

theorem nextFreeAux_fresh (occupied : List Port) :
    ∀ (fuel start : Port),
      start + fuel = maxPort occupied + 1 →
      nextFreeAux occupied fuel start ∉ occupied := by
  intro fuel
  induction fuel with
  | zero =>
      intro start h
      intro hmem
      change start ∈ occupied at hmem
      have hle := maxPort_ge_of_mem hmem
      have hs : start = maxPort occupied + 1 := by simpa using h
      have : maxPort occupied + 1 ≤ maxPort occupied := by
        simpa [hs] using hle
      exact Nat.not_succ_le_self (maxPort occupied) this
  | succ fuel ih =>
      intro start h
      unfold nextFreeAux
      split
      · rename_i hmem
        apply ih (start + 1)
        calc
          (start + 1) + fuel = start + (1 + fuel) := Nat.add_assoc start 1 fuel
          _ = start + (fuel + 1) := by rw [Nat.add_comm 1 fuel]
          _ = maxPort occupied + 1 := h
      · rename_i hnot
        intro hmem
        have hbool := (mem_true_iff start occupied).mpr hmem
        exact hnot hbool

def nextFree (occupied : List Port) (start : Port) : Port :=
  nextFreeAux occupied (maxPort occupied + 1 - start) start

theorem nextFreeAux_first (occupied : List Port) (fuel start : Port) :
    start ≤ nextFreeAux occupied fuel start ∧
      ∀ port, start ≤ port → port < nextFreeAux occupied fuel start → port ∈ occupied := by
  induction fuel generalizing start with
  | zero =>
    change start ≤ start ∧ ∀ port, start ≤ port → port < start → port ∈ occupied
    exact ⟨Nat.le_refl start, fun _ hlo hhi => (Nat.not_lt_of_ge hlo hhi).elim⟩
  | succ fuel ih =>
    simp only [nextFreeAux]
    split
    · rename_i hmem
      obtain ⟨lower, skipped⟩ := ih (start + 1)
      constructor
      · exact Nat.le_trans (Nat.le_succ start) lower
      · intro port hlo hhi
        rcases Nat.eq_or_lt_of_le hlo with heq | hlt
        · rw [← heq]
          exact (mem_true_iff start occupied).mp hmem
        · exact skipped port hlt hhi
    · exact ⟨Nat.le_refl start, fun _ hlo hhi => (Nat.not_lt_of_ge hlo hhi).elim⟩

theorem nextFree_fresh (occupied : List Port) (start : Port) :
    nextFree occupied start ∉ occupied := by
  unfold nextFree
  by_cases hle : start ≤ maxPort occupied + 1
  · apply nextFreeAux_fresh
    exact Nat.add_sub_of_le hle
  · have hzero : maxPort occupied + 1 - start = 0 :=
      Nat.sub_eq_zero_of_le (Nat.le_of_not_ge hle)
    rw [hzero]
    change start ∉ occupied
    intro hmem
    have hle' := maxPort_ge_of_mem hmem
    have hstart : maxPort occupied + 1 ≤ start := Nat.le_of_not_ge hle
    have : maxPort occupied + 1 ≤ maxPort occupied := Nat.le_trans hstart hle'
    exact Nat.not_succ_le_self (maxPort occupied) this

/-- The result is free, and every candidate from the start to the result was occupied.
    Include a self-link reservation in `occupied` to exclude it from the scan. -/
theorem nextFree_first (occupied : List Port) (start : Port) :
    start ≤ nextFree occupied start ∧ nextFree occupied start ∉ occupied ∧
      ∀ port, start ≤ port → port < nextFree occupied start → port ∈ occupied := by
  have scan := nextFreeAux_first occupied (maxPort occupied + 1 - start) start
  exact ⟨scan.1, nextFree_fresh occupied start, scan.2⟩

/-- A self-link reserves the opposite endpoint's port during an automatic scan. -/
theorem nextFree_reserved (occupied : List Port) (start reserved : Port) :
    nextFree (reserved :: occupied) start ≠ reserved ∧
      nextFree (reserved :: occupied) start ∉ occupied := by
  simpa only [List.mem_cons, not_or] using nextFree_fresh (reserved :: occupied) start

theorem addPort_reciprocal (p : Ports) (src dst : Node)
    (sport dport : Port) (h : reciprocal p) :
    reciprocal (addPort p src dst sport dport) := by
  intro b hb
  simp only [addPort, List.mem_cons] at hb ⊢
  rcases hb with hb | hb | hb
  · rw [hb]
    exact Or.inr (Or.inl rfl)
  · rw [hb]
    exact Or.inl rfl
  · exact Or.inr (Or.inr (h b hb))

end MnrProofs
