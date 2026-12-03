namespace MnrProofs

abbrev GraphNode := String
abbrev GraphKey := Int

structure Edge where
  u : GraphNode
  v : GraphNode
  key : GraphKey

abbrev Graph := List Edge

/-- All keys on the undirected edge between `a` and `b`. -/
def lookup (g : Graph) (a b : GraphNode) : List GraphKey :=
  g.filterMap fun e =>
    if (e.u = a ∧ e.v = b) ∨ (e.u = b ∧ e.v = a) then
      some e.key
    else
      none

def addEdge (g : Graph) (a b : GraphNode) (k : GraphKey) : Graph :=
  ⟨a, b, k⟩ :: g

theorem lookup_symmetric (g : Graph) (a b : GraphNode) :
    lookup g a b = lookup g b a := by
  unfold lookup
  congr 1
  funext e
  by_cases h : (e.u = a ∧ e.v = b) ∨ (e.u = b ∧ e.v = a)
  · have h' : (e.u = b ∧ e.v = a) ∨ (e.u = a ∧ e.v = b) := by
      rcases h with ⟨hu, hv⟩ | ⟨hu, hv⟩
      · exact Or.inr ⟨hu, hv⟩
      · exact Or.inl ⟨hu, hv⟩
    simp [h, h']
  · have h' : ¬ ((e.u = b ∧ e.v = a) ∨ (e.u = a ∧ e.v = b)) := by
      intro h'
      apply h
      rcases h' with ⟨hu, hv⟩ | ⟨hu, hv⟩
      · exact Or.inr ⟨hu, hv⟩
      · exact Or.inl ⟨hu, hv⟩
    simp [h, h']

theorem addEdge_symmetric (g : Graph) (a b : GraphNode) (k : GraphKey) (x y : GraphNode) :
    lookup (addEdge g a b k) x y = lookup (addEdge g a b k) y x := by
  exact lookup_symmetric (addEdge g a b k) x y

end MnrProofs
