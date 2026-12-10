import {
  clone,
  type DescMessage,
  getOption,
  type Message,
  type MessageShape,
} from "@bufbuild/protobuf";
import { type ReflectMessage, reflect } from "@bufbuild/protobuf/reflect";
import { field as fieldRules } from "@/gen/buf/validate/validate_pb";
import { element_key } from "@/models/widgets";

// A payload with its lists as long as its contract allows, for checking that its rules can be
// evaluated there: a rule that ranges over a list costs more the longer the list is. The same
// reading as themis/widgets/tests/list_limits.py, which holds the guest's validator to it.

// A value keeps its shape: each letter or digit is replaced within its own alphabet, anything else stays.
const ALPHABETS = [
  "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
  "abcdefghijklmnopqrstuvwxyz",
  "0123456789",
];

/** What makes a copy of a list's first element differ from the first and from the other copies: it
 *  is given the copy and the copy's number, from 1, and changes the copy in place. */
export type SetApart = (copy: Message, number: number) => void;

/** A copy of `payload` in which every list holding an element is as long as its `max_items` allows:
 *  each list's first element is repeated, the lists beneath it filled the same way. A list
 *  `payload` leaves empty, and one the contract states no `max_items` for, stays as it is.
 *
 *  The copies differ where the contract's declarations hold a list to distinct elements. Where the
 *  contract marks an `element_key` on the element, each copy gets a key of its own, and in a list
 *  with `repeated.unique` each copy is a value of its own, both in the shape of the first
 *  element's. `setApart` is for a list that a rule in CEL holds to distinct elements, which no
 *  declaration states: the message's type name, a dot and the list field's name, with what makes
 *  each copy differ as the rule asks.
 *
 *  A list of messages named in `asWritten`, in the same form, keeps the length `payload` gives it,
 *  with the lists beneath its elements still filled. It is for a list that no copy of its first
 *  element lengthens into a valid one, and for a list at whose limit a rule cannot be evaluated; the
 *  caller says which.
 *
 *  Raises when `payload` fills a map or a list of distinct enum members, which this does not
 *  lengthen, and when a list of distinct keys or values needs more of them than the shape of its
 *  first one has. */
export function atListLimits<Desc extends DescMessage>(
  schema: Desc,
  payload: MessageShape<Desc>,
  setApart: Readonly<Record<string, SetApart>> = {},
  asWritten: ReadonlySet<string> = new Set(),
): MessageShape<Desc> {
  const filled = clone(schema, payload);
  fill(reflect(schema, filled), setApart, asWritten);
  return filled;
}

function fill(
  message: ReflectMessage,
  setApart: Readonly<Record<string, SetApart>>,
  asWritten: ReadonlySet<string>,
): void {
  for (const field of message.fields) {
    if (!message.isSet(field)) continue;
    if (field.fieldKind === "map") throw new Error(`${field} is a map`);
    if (field.fieldKind === "message") {
      fill(message.get(field), setApart, asWritten);
    } else if (field.fieldKind === "list") {
      const list = message.get(field);
      const rules = getOption(field, fieldRules).type;
      const limit =
        rules.case === "repeated" ? Number(rules.value.maxItems) : 0;
      if (field.listKind !== "message") {
        const distinct = rules.case === "repeated" && rules.value.unique;
        if (distinct && field.listKind === "enum") {
          throw new Error(`${field} is a list of distinct enum members`);
        }
        const taken = new Set<unknown>(list);
        let latest = list.get(0);
        while (list.size < limit) {
          if (distinct) latest = nextFree(latest, taken);
          list.add(latest);
        }
        continue;
      }
      const elements = [...list] as ReflectMessage[];
      for (const element of elements) fill(element, setApart, asWritten);
      if (asWritten.has(`${field.parent.typeName}.${field.name}`)) continue;
      const key = field.message.fields.find((each) =>
        getOption(each, element_key),
      );
      const taken = new Set(
        key === undefined ? [] : elements.map((element) => element.get(key)),
      );
      let latest = key === undefined ? undefined : elements[0].get(key);
      const differ = setApart[`${field.parent.typeName}.${field.name}`];
      for (let number = 1; list.size < limit; number += 1) {
        const copy = reflect(
          field.message,
          clone(field.message, elements[0].message),
        );
        if (key !== undefined) {
          latest = nextFree(latest, taken);
          copy.set(key, latest);
        }
        if (differ !== undefined) differ(copy.message, number);
        list.add(copy);
      }
    }
  }
}

/** The first value after `value`, among those of its shape, that `taken` does not hold, which then
 *  holds it. */
function nextFree(
  value: unknown,
  taken: Set<unknown>,
): string | number | bigint {
  let following = after(value);
  while (taken.has(following)) following = after(following);
  taken.add(following);
  return following;
}

/** The value after `value` among those of its shape, counting up from its last letter or digit.
 *  Raises when `value` is the last of its shape, or of a type that has no next value. */
function after(value: unknown): string | number | bigint {
  if (typeof value === "number") return value + 1;
  if (typeof value === "bigint") return value + BigInt(1);
  if (typeof value !== "string") {
    throw new Error(`no value follows ${String(value)}`);
  }
  const characters = [...value];
  for (let index = characters.length - 1; index >= 0; index -= 1) {
    const alphabet = ALPHABETS.find((each) => each.includes(characters[index]));
    if (alphabet === undefined) continue;
    const place = alphabet.indexOf(characters[index]) + 1;
    characters[index] = alphabet[place % alphabet.length];
    if (place < alphabet.length) return characters.join("");
  }
  throw new Error(`no value of the shape of ${JSON.stringify(value)} is left`);
}
