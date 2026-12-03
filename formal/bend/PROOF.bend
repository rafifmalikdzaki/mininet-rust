import Base
import ./MODEL.bend as Model
import ./LAWS.bend as Laws

def Laws.next_key_positive(keys):
  {==}

def Laws.negative_only_key():
  {==}

law zero_is_not_positive:
  {Model.is_positive(Model.NonNegative{0n}) == False{} : Bool}

def zero_is_not_positive():
  {==}
