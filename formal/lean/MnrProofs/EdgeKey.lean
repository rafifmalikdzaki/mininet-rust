import Lean

namespace MnrProofs

/-- Python `max([0] + int_keys)`: the automatic-key floor is zero. -/
def maxKey : List Int → Int
  | [] => 0
  | k :: ks => max k (maxKey ks)

/-- Python `max([0] + int_keys) + 1`. -/
def nextKey (keys : List Int) : Int := maxKey keys + 1

/-- The pre-fix Rust behavior: no zero floor when int keys exist. -/
def oldNextKey : List Int → Int
  | [] => 1
  | k :: ks => ks.foldl max k + 1

theorem maxKey_nonneg (keys : List Int) : 0 ≤ maxKey keys := by
  induction keys with
  | nil => simp [maxKey]
  | cons k ks ih =>
      simp only [maxKey]
      exact Int.le_trans ih (Int.le_max_right k (maxKey ks))

theorem maxKey_ge_of_mem {k : Int} {keys : List Int} (h : k ∈ keys) :
    k ≤ maxKey keys := by
  induction keys with
  | nil => cases h
  | cons x xs ih =>
      simp only [maxKey] at h ⊢
      rcases (by simpa [eq_comm] using h : x = k ∨ k ∈ xs) with rfl | h
      · exact Int.le_max_left _ _
      · exact Int.le_trans (ih h) (Int.le_max_right _ _)

theorem nextKey_pos (keys : List Int) : 0 < nextKey keys := by
  unfold nextKey
  have h := maxKey_nonneg keys
  omega

theorem nextKey_not_mem (keys : List Int) : nextKey keys ∉ keys := by
  intro h
  have hle := maxKey_ge_of_mem h
  unfold nextKey at hle
  omega

example : oldNextKey [-1] = 0 := by decide
example : nextKey [-1] = 1 := by decide
example : nextKey [-5, -2] = 1 := by decide

#check nextKey_not_mem
#print axioms nextKey_not_mem

end MnrProofs
