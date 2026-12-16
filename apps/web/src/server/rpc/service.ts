import type { MessageInitShape } from "@bufbuild/protobuf";
import type { ServiceImpl } from "@connectrpc/connect";
import { Representation } from "@/models/literature";
import type {
  CreateAnalysisResponseSchema,
  Workbench,
} from "@/models/workbench";
import { clinvarMaskFor, type SessionClinVarMask } from "@/server/clinvar-mask";
import { literaturePort, splicePort } from "@/server/context";
import { dataScopeFor, type SessionDataScope } from "@/server/data-scope";
import { ClientInputError } from "@/server/errors";
import { requireUserContext } from "./context";

// The Workbench service implementation (schema/proto/themis/workbench/rpc/workbench.proto).
// The analysis and workspace-repository methods read their caller through `requireUserContext` and
// reach the data plane and the repository only through that caller's `AuthorizedBackend`, so each
// access is membership-scoped by construction. The paper methods (`describePaper`/`locate`) read the
// shared corpus through the literature port instead — admission only, not Project-scoped — but still call
// `requireUserContext` as the fail-loud backstop every method shares: it raises if the identity
// interceptor did not run, so an unwired chokepoint can never serve them either. `predictSpliceAi2`
// is admission-only in the same way: a variant belongs to no Project. The family methods
// name a Project and reach the sample registry through the same `AuthorizedBackend`, which finds the
// caller a member of it first. Browser-controlled request fields are validated
// here (a blank doc_id, an unspecified representation) so a client slip surfaces as InvalidArgument
// rather than a masked Internal. The methods do no reshaping — the backend and the port already
// return view-model messages, and Connect serializes them.
//
// `listProjects` and `listAnalyses` stay routed with no browser caller: the pages read them through
// `AuthorizedBackend` server-side, but this seam is deliberately consumable by code we do not control
// (proto.md §"Bucket 2"), and a read is what such a caller reaches for first. `handler.test.ts` is
// therefore the only thing exercising their authorization — treat it as load-bearing rather than
// incidental. `Analysis.session_id` rides along on `listAnalyses`; it is not a credential, since a
// session's bearer is a KMS MAC over it and the key material never leaves KMS.

export const workbenchService: ServiceImpl<typeof Workbench> = {
  async listProjects(_request, ctx) {
    const { backend } = requireUserContext(ctx);
    return { projects: await backend.listProjects() };
  },

  async createAnalysis(request, ctx) {
    const { backend } = requireUserContext(ctx);
    // `inputs` is validated present by the boundary interceptor; the backend renders the agent's
    // kickoff text from it.
    if (!request.inputs) throw new Error("create request carries no inputs");
    const created = await backend.createAnalysis({
      inputs: request.inputs,
      projectId: request.projectId,
      session: {
        dataScope: dataScopeFor(request.inputs, request.dataScope),
        clinvarMask: clinvarMaskFor(request.clinvarMask),
      },
      run: { modelId: request.modelId, effort: request.effort },
    });
    return {
      id: created.analysis.id,
      dataScope: replyDataScope(created.session.dataScope),
      clinvarMaskSize: replyClinVarMaskSize(created.session.clinvarMask),
      modelId: created.analysis.modelId,
      effort: created.analysis.effort,
    };
  },

  async listAnalyses(request, ctx) {
    const { backend } = requireUserContext(ctx);
    return { analyses: await backend.listAnalyses(request.projectId) };
  },

  async poll(request, ctx) {
    const { backend } = requireUserContext(ctx);
    return backend.pollEvents(request.analysisId, request.cursor, ctx.signal);
  },

  async getThread(request, ctx) {
    const { backend } = requireUserContext(ctx);
    return backend.getThread(
      request.analysisId,
      request.threadId,
      request.cursor,
    );
  },

  async steer(request, ctx) {
    const { backend } = requireUserContext(ctx);
    // `text` is non-blank and bounded by the boundary interceptor, `analysis_id` non-empty, and
    // `request_id` a UUID.
    await backend.steerAnalysis(
      request.analysisId,
      request.text,
      request.requestId,
    );
    return {};
  },

  async interrupt(request, ctx) {
    const { backend } = requireUserContext(ctx);
    return {
      stored: await backend.interruptAnalysis(
        request.analysisId,
        request.requestId,
      ),
    };
  },

  async readStoredConversation(request, ctx) {
    const { backend } = requireUserContext(ctx);
    return backend.readStoredConversation(
      request.analysisId,
      request.threadId,
      request.cursor,
    );
  },

  async readWorkspaceRefDoc(request, ctx) {
    const { backend } = requireUserContext(ctx);
    return backend.readWorkspaceRefDoc(request.analysisId, ctx.signal);
  },

  async listWorkspacePacks(request, ctx) {
    const { backend } = requireUserContext(ctx);
    return backend.listWorkspacePacks(request.analysisId, ctx.signal);
  },

  async publishWorkspace(request, ctx) {
    const { backend } = requireUserContext(ctx);
    // `intent` is validated present by the boundary interceptor, and `pack_bytes` to match it.
    if (!request.intent) throw new Error("publish request carries no intent");
    return backend.publishWorkspace(
      request.analysisId,
      request.intent,
      request.packBytes,
    );
  },

  async describePaper(request, ctx) {
    requireUserContext(ctx);
    if (request.docId === "") throw new ClientInputError("doc_id is required");
    return literaturePort().describePaper(request.docId);
  },

  async locate(request, ctx) {
    requireUserContext(ctx);
    if (request.docId === "") throw new ClientInputError("doc_id is required");
    if (request.representation === Representation.UNSPECIFIED) {
      throw new ClientInputError("representation must be specified");
    }
    return literaturePort().locate(
      request.docId,
      request.quote,
      request.representation,
    );
  },

  // The family id of a description's request is held to the rule its message carries by the
  // boundary interceptor: the sample metadata service refuses what breaks it, and its refusal would
  // reach the browser masked. The Project's id needs no rule: one that names no Project of the
  // caller's is not found.
  async listProjectFamilies(request, ctx) {
    const { backend } = requireUserContext(ctx);
    return backend.listProjectFamilies(request.projectId, ctx.signal);
  },

  async describeProjectFamily(request, ctx) {
    const { backend } = requireUserContext(ctx);
    return backend.describeProjectFamily(
      request.projectId,
      request.familyId,
      ctx.signal,
    );
  },

  // The variant goes to the evidence service as the browser sent it: that service holds the rule
  // for a variant's form, and its refusal of one comes back as the answer's `not_scored`.
  async predictSpliceAi2(request, ctx) {
    requireUserContext(ctx);
    return splicePort().predictSpliceAi2(request.variant, ctx.signal);
  },
};

type CreateReply = MessageInitShape<typeof CreateAnalysisResponseSchema>;

/** A session's data scope as the create reply states it: its families, also where it lists
 *  none, so the reply's scope is never left unset. */
function replyDataScope(scope: SessionDataScope): CreateReply["dataScope"] {
  return { familyIds: [...scope.familyIds] };
}

/** A session's ClinVar mask as the create reply states it: the number of entries in each list and
 *  none of the entries, also for the empty mask, so the reply's size is never left unset. */
function replyClinVarMaskSize(
  mask: SessionClinVarMask,
): CreateReply["clinvarMaskSize"] {
  return {
    smallVariantEntries: mask.smallVariants.length,
    structuralVariantEntries: mask.structuralVariants.length,
  };
}
