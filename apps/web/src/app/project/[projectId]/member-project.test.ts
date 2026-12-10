import { describe, expect, test } from "bun:test";
import { create } from "@bufbuild/protobuf";
import { ProjectSchema } from "@/models/workbench";
import { memberProject } from "./member-project";

// A page of a Project starts here: the Project is the caller's to see, or the page is a 404.

const mine = {
  listProjects: async () => [create(ProjectSchema, { id: "ds-a" })],
};

describe("memberProject", () => {
  test("answers the Project the caller is a member of", async () => {
    expect((await memberProject(mine, "ds-a")).id).toBe("ds-a");
  });

  test.each([
    ["a Project the caller is no member of", "ds-b"],
    ["no Project", ""],
  ])("%s ends the page as Next's 404", async (_name, projectId) => {
    const ended = await memberProject(mine, projectId).then(
      () => null,
      (error: unknown) => error,
    );
    // What `notFound()` throws, by the digest Next reads it by.
    expect((ended as { digest?: string }).digest).toBe(
      "NEXT_HTTP_ERROR_FALLBACK;404",
    );
  });
});
