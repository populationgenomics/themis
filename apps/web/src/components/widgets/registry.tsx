import type { DescMessage, MessageShape } from "@bufbuild/protobuf";
import type { Any } from "@bufbuild/protobuf/wkt";
import type { ComponentType, ReactNode } from "react";
import {
  CandidateDiagnosesSchema,
  CaseOverviewSchema,
  ChecklistSchema,
  Svcv4ClassificationSchema,
  TranscriptMapSchema,
} from "@/models/widgets";
import { readPayload } from "@/widgets/asset";
import type { FileAtCommit } from "@/workspace-copy/copy";
import { CandidateDiagnosesWidget } from "./candidate-diagnoses/candidate-diagnoses";
import { CaseOverviewWidget } from "./case-overview/case-overview";
import { ChecklistWidget } from "./checklist";
import type { WidgetContext } from "./revision";
import { Svcv4ClassificationWidget } from "./svcv4/svcv4-classification";
import { TranscriptMapWidget } from "./transcript-map/transcript-map";

// The widget types this build draws, each payload type mapped to the component that draws it. Written
// by hand: behind each entry is a component somebody wrote, so the mapping is a decision, not a naming
// convention (docs/design/document-widgets.md, "Declaring a widget type"). registry.test.ts fails a
// message the `widget` option marks that has no entry here; a type whose component is not written yet
// is registered with `placeholder`.

/** A payload type and how its asset is drawn. */
export interface RegisteredWidget {
  schema: DescMessage;
  /** Parse and validate the payload `wrapped`, read from the file `asset`, carries, and bind it to
   *  its component; null for a type registered before its component, which draws as a
   *  placeholder. Raises `AssetError` when the payload does not parse or fails its rules. */
  read(
    wrapped: Any,
    asset: FileAtCommit,
  ): ((context: WidgetContext) => ReactNode) | null;
}

/** Props of a widget component: its payload, the asset's bytes and tree mode it was read from, from
 *  which an edit makes the asset's new bytes, and where it was read from. */
export type WidgetProps<Payload> = WidgetContext & {
  payload: Payload;
  asset: FileAtCommit;
};

function widget<Desc extends DescMessage>(
  schema: Desc,
  Component: ComponentType<WidgetProps<MessageShape<Desc>>>,
): RegisteredWidget {
  return {
    schema,
    read: (wrapped, asset) => {
      const payload = readPayload(wrapped, schema);
      return (context) => (
        <Component
          key={context.path}
          {...context}
          payload={payload}
          asset={asset}
        />
      );
    },
  };
}

/** A payload type registered before its component: its payload is read and validated as a widget's
 *  is, and draws what a type with no entry draws. The component's change replaces the entry. */
export function placeholder(schema: DescMessage): RegisteredWidget {
  return {
    schema,
    read: (wrapped) => {
      readPayload(wrapped, schema);
      return null;
    },
  };
}

/** Every widget type this build draws, by payload type name. */
export const WIDGETS: ReadonlyMap<string, RegisteredWidget> = new Map(
  [
    widget(CandidateDiagnosesSchema, CandidateDiagnosesWidget),
    widget(CaseOverviewSchema, CaseOverviewWidget),
    widget(ChecklistSchema, ChecklistWidget),
    widget(Svcv4ClassificationSchema, Svcv4ClassificationWidget),
    widget(TranscriptMapSchema, TranscriptMapWidget),
  ].map((entry) => [entry.schema.typeName, entry]),
);
