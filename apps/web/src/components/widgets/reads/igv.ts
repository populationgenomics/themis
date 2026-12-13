import type { Browser, CreateOpt, IGV } from "igv";
import type { Anchor } from "@/components/ui/tooltip";
import { keepStretch, type StretchBrowser } from "./keep-stretch";
import { READS_VIEW_CSS } from "./reads-view-css";

// igv.js as the reads view uses it: it draws reads, pans and zooms. Off, because each asks a server
// outside the app: the list of hosted genomes and the search for a name that is no locus of the
// genome (`OutsideLookupsOff`), and every pop-up and menu (`silence`), which look a clicked base up
// at ClinVar and send a read's bases to a BLAT service. One request has no switch: after a failed
// load igv.js fetches a table of moved URLs from igv.org, which the page's `connect-src` alone
// refuses, as it refuses the other hosts (lib/csp.ts). Off for another reason is the hover text
// igv.js gives a track's label, which the browser draws in its own style and which repeats the
// label: the view hears which label the pointer is over (`watchLabels`) and draws its own.

/** The two options that keep igv.js from asking igv.org at creation and on a search. igv.js reads
 *  both; its declarations leave the first out and admit only a service's settings for the second. */
interface OutsideLookupsOff {
  /** igv.js fetches its list of hosted genomes unless this is false. */
  loadDefaultGenomes: false;
  /** igv.js sends a searched name that is no locus of the genome to a lookup service unless this
   *  is false. A locus the view opens at is searched for, so one the genome lacks would go there. */
  search: false;
}

/** Options igv.js reads at creation that its declarations leave out. */
interface UndeclaredOptions {
  showIdeogram: boolean;
  showControls: boolean;
  showRuler: boolean;
  showCenterGuide: boolean;
  showCursorTrackingGuide: boolean;
  showSVGButton: boolean;
  showCircularView: boolean;
  /** False leaves no room for the tracks' menus, which the view keeps off. */
  showGearColumn: boolean;
  /** False leaves no room for the handles a track is dragged to another place by. */
  showTrackDragHandles: boolean;
}

type DeclaredOptions = Extract<CreateOpt, { reference: unknown }>;

/** A track of a type igv.js has itself. */
type DeclaredTrack = NonNullable<DeclaredOptions["tracks"]>[number];

declare const ownTrackBrand: unique symbol;

/** A track of a type the app adds to igv.js (`loadIgvWith`), with what that type's class reads.
 *  Only `ownTrack` makes one. */
export type OwnTrack = { type: string; name: string } & {
  readonly [ownTrackBrand]: true;
};

/** The config of a track of a type the app adds to igv.js. igv.js's declarations know its own
 *  types alone, so the config is checked against the type's own declaration, `Config`, here. */
export function ownTrack<Config extends { type: string; name: string }>(
  config: Config,
): OwnTrack {
  return config as unknown as OwnTrack;
}

/** What a view creates a browser with: igv.js's options for a reference of the app's own, with
 *  both lookups outside the app off. */
export type ReadsBrowserOptions = Omit<
  DeclaredOptions,
  "search" | "locus" | "tracks"
> &
  UndeclaredOptions &
  OutsideLookupsOff & {
    /** The loci the browser opens at, each as `chr:start-end`, separated by spaces. */
    locus: string;
    tracks?: (DeclaredTrack | OwnTrack)[];
  };

const HTML_ENTITIES: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

declare const htmlTextBrand: unique symbol;

/** HTML that stands for exactly the characters of a text. Only `htmlText` makes one. */
type HtmlText = string & { readonly [htmlTextBrand]: true };

/** `text` as HTML that stands for exactly its characters. */
function htmlText(text: string): HtmlText {
  return text.replace(
    /[&<>"']/g,
    (character) => HTML_ENTITIES[character],
  ) as HtmlText;
}

type Track = DeclaredTrack | OwnTrack;

/** The options as igv.js is created with them: a view's options with every track's name as HTML
 *  text. */
type IgvOptions = Omit<ReadsBrowserOptions, "tracks"> & {
  tracks?: (Track & { name?: HtmlText })[];
};

/** The options as igv.js is created with them. igv.js sets a track's name as markup, in the
 *  track's label and in the alert of a load that failed, and a name is data, an id of the
 *  registry's: it goes as HTML text, which igv.js draws as the name's own characters. Every other
 *  string of the options is the app's own or a URL with its parts percent-encoded, and a locus
 *  holds a chromosome that the widget's contract admits by a pattern. */
function forIgv(options: ReadsBrowserOptions): IgvOptions {
  return {
    ...options,
    tracks: options.tracks?.map(
      (track) =>
        // The one place a track's name becomes HTML text, which the cast states.
        (track.name === undefined
          ? track
          : { ...track, name: htmlText(track.name) }) as Track & {
          name?: HtmlText;
        },
    ),
  };
}

/** igv.js's module, as far as the view's browsers call it. */
export type IgvModule = Pick<IGV, "createBrowser" | "removeBrowser">;

/** Have `igv` draw a browser in `host`. The one place that hands igv.js its options, and it takes
 *  a track's name as HTML text alone. */
function create(
  igv: IgvModule,
  host: HTMLElement,
  options: IgvOptions,
): Promise<Browser> {
  // igv.js reads `search: false`, which its declarations do not admit.
  return igv.createBrowser(host, options as unknown as CreateOpt);
}

/** What the view does with a browser igv.js drew. */
export interface ReadsBrowser {
  /** Call `handler` with the stretches on screen whenever they change. */
  on(
    event: "locuschange",
    handler: (frames: { getLocusString(): string }[]) => void,
  ): void;
  zoomIn(): void;
  zoomOut(): void;
  /** Go to a locus, or to several separated by spaces. */
  search(locus: string): void;
}

/** A track's label that the pointer is over: the name igv.js drew in it, and its box in the
 *  viewport. */
export interface PointedLabel {
  name: string;
  box: Anchor;
}

/** The two calls the view makes of igv.js's module. */
export interface Igv {
  /** Draw a browser in `host`. `onLabel` is called with the label of a track when the pointer
   *  comes over it, and with null when the pointer comes over anything else igv.js drew or leaves
   *  the label. */
  createBrowser(
    host: HTMLElement,
    options: ReadsBrowserOptions,
    onLabel: (label: PointedLabel | null) => void,
  ): Promise<ReadsBrowser>;
  removeBrowser(browser: ReadsBrowser): void;
}

/** How a view gets igv.js: by a load that happens when the first view opens. */
export type LoadIgv = () => Promise<Igv>;

/** Whether an event started in one of igv.js's track viewports. */
function inViewport(event: Event): boolean {
  return event
    .composedPath()
    .some(
      (node) =>
        node instanceof Element && node.classList.contains("igv-viewport"),
    );
}

/** Keep clicks from igv.js's viewports, so it opens no pop-up for a read and asks no server about
 *  one, and keep every right-click from it, so it opens no menu. Panning is by mouse-down and
 *  mouse-move, which pass. Returns how to undo both. */
function silence(root: ShadowRoot): () => void {
  const click = (event: Event): void => {
    if (inViewport(event)) event.stopPropagation();
  };
  const contextMenu = (event: Event): void => event.stopPropagation();
  root.addEventListener("click", click, true);
  root.addEventListener("contextmenu", contextMenu, true);
  return () => {
    root.removeEventListener("click", click, true);
    root.removeEventListener("contextmenu", contextMenu, true);
  };
}

/** Tell `onLabel` which track's label the pointer is over, and take from that label the `title`
 *  igv.js gives it, which would open the browser's own hover text beside the app's. igv.js draws
 *  every label anew at each search, so a label is met where the pointer reaches it. A touch is no
 *  hover. Returns how to stop. */
function watchLabels(
  root: ShadowRoot,
  onLabel: (label: PointedLabel | null) => void,
): () => void {
  const labelAt = (event: Event): Element | null =>
    event.target instanceof Element
      ? event.target.closest(".igv-track-label")
      : null;
  const over = (event: Event): void => {
    const label = labelAt(event);
    if (
      label === null ||
      (event instanceof PointerEvent && event.pointerType === "touch")
    ) {
      onLabel(null);
      return;
    }
    label.removeAttribute("title");
    const { left, right, top, bottom } = label.getBoundingClientRect();
    onLabel({ name: label.textContent, box: { left, right, top, bottom } });
  };
  const out = (event: Event): void => {
    if (labelAt(event) !== null) onLabel(null);
  };
  root.addEventListener("pointerover", over, true);
  root.addEventListener("pointerout", out, true);
  return () => {
    root.removeEventListener("pointerover", over, true);
    root.removeEventListener("pointerout", out, true);
  };
}

/** What the view calls of `igv`, igv.js's module. A browser it creates has the app's stylesheet in
 *  its shadow root and its menus off, tells which track's label the pointer is over, keeps the
 *  stretch it shows when its host's width changes, and loses all four when it is removed. */
export function readsIgv(igv: IgvModule): Igv {
  const removals = new WeakMap<ReadsBrowser, () => void>();
  return {
    async createBrowser(host, options, onLabel) {
      const keeper = keepStretch(
        {
          width: () => host.clientWidth,
          observe(onChange) {
            const observer = new ResizeObserver(onChange);
            observer.observe(host);
            return () => observer.disconnect();
          },
        },
        options.locus,
      );
      let browser: Browser;
      try {
        browser = await create(igv, host, forIgv(options));
      } catch (error) {
        keeper.stop();
        throw error;
      }
      const root = host.shadowRoot;
      if (root === null) {
        keeper.stop();
        igv.removeBrowser(browser);
        throw new Error(
          "igv.js drew outside a shadow root, where its menus cannot be kept off",
        );
      }
      const style = new CSSStyleSheet();
      style.replaceSync(READS_VIEW_CSS);
      root.adoptedStyleSheets = [...root.adoptedStyleSheets, style];
      const unsilence = silence(root);
      const unwatch = watchLabels(root, onLabel);
      // A click that reached igv.js all the same opens no pop-up.
      browser.on("trackclick", () => false);
      // igv.js's search returns a promise, which its declarations leave out.
      keeper.follow(browser as unknown as StretchBrowser);
      removals.set(browser, () => {
        keeper.stop();
        unsilence();
        unwatch();
        root.adoptedStyleSheets = root.adoptedStyleSheets.filter(
          (adopted) => adopted !== style,
        );
        igv.removeBrowser(browser);
      });
      return browser;
    },
    removeBrowser(browser) {
      const remove = removals.get(browser);
      if (remove === undefined) {
        throw new Error("igv.js is asked to remove a browser it did not draw");
      }
      removals.delete(browser);
      remove();
    },
  };
}

/** igv.js's base class of a track, as far as a track of the app's own builds on it. */
export interface TrackBaseClass {
  new (config: object, browser: unknown): { init(config: object): void };
}

/** A track type the app adds to igv.js: the name a track's `type` states, and the type's class,
 *  made from igv.js's own base class of a track. */
export interface OwnTrackType {
  /** In lower case: igv.js lower-cases a track's type before it looks the type up. */
  type: string;
  classFrom(TrackBase: TrackBaseClass): TrackBaseClass;
}

/** igv.js's module with the two parts that add a track type, which it exports and its
 *  declarations leave out. */
export interface ExtendableIgvModule extends IgvModule {
  TrackBase: TrackBaseClass;
  registerTrackClass(type: string, trackClass: TrackBaseClass): void;
}

/** Add `types` to `igv`. igv.js keeps its track types in one table for the page, so a type added
 *  twice is the same type. */
export function registerOwnTracks(
  igv: ExtendableIgvModule,
  types: readonly OwnTrackType[],
): void {
  if (types.length === 0) return;
  if (
    typeof igv.TrackBase !== "function" ||
    typeof igv.registerTrackClass !== "function"
  ) {
    throw new Error(
      "igv.js exports no base class of a track or no way to add a track type: read the pinned version's exports again",
    );
  }
  for (const { type, classFrom } of types) {
    if (type !== type.toLowerCase()) {
      throw new Error(`a track type igv.js would never find: ${type}`);
    }
    igv.registerTrackClass(type, classFrom(igv.TrackBase));
  }
}

/** How a view gets igv.js with `types` added to it. igv.js's ES module is loaded on the first call
 *  of a page: its bundle is large and touches `document` where it is evaluated. */
export function loadIgvWith(types: readonly OwnTrackType[]): LoadIgv {
  return async () => {
    const igv = (await import("igv/dist/igv.esm.js"))
      .default as unknown as ExtendableIgvModule;
    registerOwnTracks(igv, types);
    return readsIgv(igv);
  };
}

/** igv.js as the reads view uses it, with no track type added. */
export const loadIgv: LoadIgv = loadIgvWith([]);
