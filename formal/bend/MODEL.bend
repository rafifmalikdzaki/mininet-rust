import Base

type Key is Data:
  Negative{n: Nat}
  NonNegative{n: Nat}

# Python max([0] + int_keys); negative keys contribute nothing.
def max_key(keys: List<Key>) -> Nat:
  match keys:
    case Nil{}:
      0n
    case Con{h, t}:
      match h:
        case Negative{_}:
          max_key(t)
        case NonNegative{+n}:
          Nat.max(n, max_key(t))

def next_key(keys: List<Key>) -> Key:
  NonNegative{1n+max_key(keys)}

def is_positive(key: Key) -> Bool:
  match key:
    case Negative{_}:
      False{}
    case NonNegative{n}:
      match n:
        case 0n:
          False{}
        case 1n+_:
          True{}
