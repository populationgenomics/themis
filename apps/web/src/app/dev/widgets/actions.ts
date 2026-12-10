"use server";

import { headers } from "next/headers";
import { notFound, redirect } from "next/navigation";
import { selectedBackend } from "@/server/backend";
import { userContext } from "@/server/context";
import {
  exampleDocument,
  familyOfExamples,
  listExamples,
} from "@/server/widget-examples";

/** Open the examples the form names, read from disk now, in a new Analysis, and go to it: the
 *  form's `group`, and its `name` for one example, or every example in the group without one. A
 *  form with a `family` opens only the group's examples about that family, by the registry's id,
 *  or with an empty one those about none. The Analysis is a case analysis of the family the
 *  examples are about, and a free-form one where they are about none. */
export async function openExamples(form: FormData): Promise<void> {
  if (selectedBackend() !== "fixture") notFound();
  const group = form.get("group");
  const name = form.get("name");
  const family = form.get("family");
  if (typeof group !== "string" || group === "") {
    throw new Error("the form names no example group");
  }
  const chosen = listExamples().filter(
    (example) =>
      example.group === group &&
      (typeof name !== "string" || example.name === name) &&
      (typeof family !== "string" || (example.familyId ?? "") === family),
  );
  if (chosen.length === 0) {
    throw new Error(
      `no example ${group}${typeof name === "string" ? `/${name}` : ""}`,
    );
  }
  const title =
    typeof name === "string"
      ? `Widget example: ${group}/${name}`
      : `Widget examples: ${group}`;
  const { backend } = await userContext(await headers());
  const analysis = await backend.seedDocument(
    title,
    exampleDocument(title, chosen),
    familyOfExamples(chosen),
  );
  redirect(`/analysis/${analysis.id}`);
}
