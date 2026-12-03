import Base
import ./MODEL.bend as Model

law next_key_positive:
  for keys: List<Model.Key>
  {Model.is_positive(Model.next_key(keys)) == True{} : Bool}

law negative_only_key:
  {Model.next_key([Model.Negative{0n}]) == Model.NonNegative{1n} : Model.Key}
