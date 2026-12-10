import { getOption } from "@bufbuild/protobuf";
import { field as fieldRules } from "@/gen/buf/validate/validate_pb";
import { DataScopeSchema } from "@/models/workbench";

// The contract's rules for the families a create request states as its data scope
// (docs/design/access-control.md, "The data scope of an Analysis").

/** What the contract holds the family ids of a data scope to, besides listing each once: the
 *  pattern of one id and the most ids a scope may list. Both are read off the contract's generated
 *  descriptor, so a form that checks with them and the boundary that validates the request apply
 *  one rule. Raises when the contract states either in another form. */
export function familyScopeRules(): { idPattern: RegExp; maxFamilies: number } {
  const rules = getOption(DataScopeSchema.field.familyIds, fieldRules);
  if (rules.type.case !== "repeated") {
    throw new Error(
      "the contract holds a data scope's family ids to no list rule",
    );
  }
  const { items, maxItems } = rules.type.value;
  if (items?.type.case !== "string" || items.type.value.pattern === "") {
    throw new Error(
      "the contract holds a data scope's family ids to no pattern",
    );
  }
  const maxFamilies = Number(maxItems);
  if (maxFamilies === 0) {
    throw new Error("the contract holds a data scope to no largest size");
  }
  return { idPattern: new RegExp(items.type.value.pattern), maxFamilies };
}
