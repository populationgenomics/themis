import {
  clone,
  type DescMessage,
  getOption,
  type MessageShape,
} from "@bufbuild/protobuf";
import { type ReflectMessage, reflect } from "@bufbuild/protobuf/reflect";
import { field as fieldRules } from "@/gen/buf/validate/validate_pb";
import { element_key } from "@/models/widgets";

// A payload with its lists as long as its contract allows, for checking that its rules can be
// evaluated there: a rule that ranges over a list costs more the longer the list is. The same
// reading as themis/widgets/tests/list_limits.py, which holds the guest's validator to it.

// A key keeps its shape: each letter or digit is replaced within its own alphabet, anything else stays.
const ALPHABETS = [
  "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
  "abcdefghijklmnopqrstuvwxyz",
  "0123456789",
];

/** A copy of `payload` in which every list holding an element is as long as its `max_items` allows:
 *  each list's first element is repeated, the lists beneath it filled the same way. Where the
 *  contract marks an `element_key` on the element, each copy gets a key of its own, in the shape of
 *  the first element's. A list `payload` leaves empty, and one the contract states no `max_items`
 *  for, stays as it is. Raises when `payload` fills a map, which this does not lengthen, and when a
 *  keyed list needs more keys than the shape of its first element's key has. */
export function atListLimits<Desc extends DescMessage>(
  schema: Desc,
  payload: MessageShape<Desc>,
): MessageShape<Desc> {
  const filled = clone(schema, payload);
  fill(reflect(schema, filled));
  return filled;
}

function fill(message: ReflectMessage): void {
  for (const field of message.fields) {
    if (!message.isSet(field)) continue;
    if (field.fieldKind === "map") throw new Error(`${field} is a map`);
    if (field.fieldKind === "message") {
      fill(message.get(field));
    } else if (field.fieldKind === "list") {
      const list = message.get(field);
      const rules = getOption(field, fieldRules).type;
      const limit =
        rules.case === "repeated" ? Number(rules.value.maxItems) : 0;
      if (field.listKind !== "message") {
        while (list.size < limit) list.add(list.get(0));
        continue;
      }
      const elements = [...list] as ReflectMessage[];
      for (const element of elements) fill(element);
      const key = field.message.fields.find((each) =>
        getOption(each, element_key),
      );
      const taken = new Set(
        key === undefined ? [] : elements.map((element) => element.get(key)),
      );
      let latest = key === undefined ? undefined : elements[0].get(key);
      while (list.size < limit) {
        const copy = reflect(
          field.message,
          clone(field.message, elements[0].message),
        );
        if (key !== undefined) {
          do latest = after(latest);
          while (taken.has(latest));
          taken.add(latest);
          copy.set(key, latest);
        }
        list.add(copy);
      }
    }
  }
}

/** The key after `key` among those of its shape, counting up from its last letter or digit. Raises
 *  when `key` is the last of its shape, or of a type that has no next key. */
function after(key: unknown): string | number | bigint {
  if (typeof key === "number") return key + 1;
  if (typeof key === "bigint") return key + BigInt(1);
  if (typeof key !== "string") throw new Error(`no key follows ${String(key)}`);
  const characters = [...key];
  for (let index = characters.length - 1; index >= 0; index -= 1) {
    const alphabet = ALPHABETS.find((each) => each.includes(characters[index]));
    if (alphabet === undefined) continue;
    const place = alphabet.indexOf(characters[index]) + 1;
    characters[index] = alphabet[place % alphabet.length];
    if (place < alphabet.length) return characters.join("");
  }
  throw new Error(`no key of the shape of ${JSON.stringify(key)} is left`);
}
