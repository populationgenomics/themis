// The least DOM react-dom's client renderer needs, for a test that mounts a component and changes
// its props: nodes, text, attributes and listeners, and nothing it does not call. `install` puts it
// on the global object and returns what takes it off again.
//
// The process has one document. `react-dom/client` keeps the document it is first loaded under for
// as long as its module lives, and its resource dispatcher (`preload` and the like) stays on
// `react-dom` with it, where a server render in a later test file reaches it. So `install` hands
// out the same document every time, and that document answers a resource hint.
//
// A component that is mounted keeps its timers and subscriptions, which its unmount cancels. One
// that fires once the DOM is gone updates the component, React then reads `window`, and the error
// fails whichever test of whichever file runs at that moment. So a root is unmounted before its
// document goes: `uninstall` fails while a root is mounted in the body and says where each was put
// there, a container leaves the body only unmounted, and `install` fails over a DOM that is still
// installed.

class MiniNode {
  childNodes: MiniNode[] = [];
  parentNode: MiniNode | null = null;
  nodeType = 1;
  nodeName = "";
  listeners: Record<string, ((event: unknown) => void)[]> = {};

  constructor(public ownerDocument: MiniDocument | null) {}

  get firstChild(): MiniNode | null {
    return this.childNodes[0] ?? null;
  }

  get lastChild(): MiniNode | null {
    return this.childNodes[this.childNodes.length - 1] ?? null;
  }

  get nextSibling(): MiniNode | null {
    const parent = this.parentNode;
    if (parent === null) return null;
    return parent.childNodes[parent.childNodes.indexOf(this) + 1] ?? null;
  }

  get parentElement(): MiniElement | null {
    const parent = this.parentNode;
    return parent instanceof MiniElement ? parent : null;
  }

  appendChild(child: MiniNode): MiniNode {
    child.parentNode?.removeChild(child);
    this.childNodes.push(child);
    child.parentNode = this;
    return child;
  }

  insertBefore(child: MiniNode, before: MiniNode | null): MiniNode {
    if (before === null) return this.appendChild(child);
    child.parentNode?.removeChild(child);
    this.childNodes.splice(this.childNodes.indexOf(before), 0, child);
    child.parentNode = this;
    return child;
  }

  removeChild(child: MiniNode): MiniNode {
    this.childNodes.splice(this.childNodes.indexOf(child), 1);
    child.parentNode = null;
    return child;
  }

  addEventListener(type: string, listener: (event: unknown) => void): void {
    this.listeners[type] ??= [];
    this.listeners[type].push(listener);
  }

  removeEventListener(type: string, listener: (event: unknown) => void): void {
    const list = this.listeners[type];
    if (list === undefined) return;
    const index = list.indexOf(listener);
    if (index >= 0) list.splice(index, 1);
  }

  get textContent(): string {
    return this.childNodes.map((child) => child.textContent).join("");
  }

  set textContent(value: string) {
    this.childNodes = [];
    if (value !== "") this.appendChild(new MiniText(this.ownerDocument, value));
  }
}

class MiniText extends MiniNode {
  constructor(
    ownerDocument: MiniDocument | null,
    public nodeValue: string,
  ) {
    super(ownerDocument);
    this.nodeType = 3;
    this.nodeName = "#text";
  }

  override get textContent(): string {
    return this.nodeValue;
  }

  override set textContent(value: string) {
    this.nodeValue = value;
  }
}

export class MiniElement extends MiniNode {
  attributes: Record<string, string> = {};
  namespaceURI = "http://www.w3.org/1999/xhtml";
  tagName: string;
  style: Record<string, unknown> & {
    setProperty(key: string, value: string): void;
    removeProperty(key: string): void;
  };
  checked = false;
  selected = false;
  defaultSelected = false;
  scrollHeight = 0;
  private currentValue: string | null = null;

  get value(): string {
    if (this.tagName === "SELECT") {
      return (
        this.options.find((opt) => opt.selected)?.value ??
        this.options[0]?.value ??
        ""
      );
    }
    if (this.tagName === "OPTION") {
      return (
        this.currentValue ?? this.getAttribute("value") ?? this.textContent
      );
    }
    return this.currentValue ?? this.getAttribute("value") ?? "";
  }

  set value(next: string) {
    const text = String(next);
    if (this.tagName === "SELECT") {
      for (const opt of this.options) opt.selected = opt.value === text;
      return;
    }
    this.currentValue = text;
  }

  /** An input's kind, which react-dom reads to tell a text field from a checkbox. As in a browser,
   *  an input that states none is a text field. */
  get type(): string {
    return (
      this.getAttribute("type") ?? (this.tagName === "INPUT" ? "text" : "")
    );
  }

  set type(next: string) {
    this.setAttribute("type", next);
  }

  get options(): MiniElement[] {
    return findAll(
      this,
      (node) => node instanceof MiniElement && node.tagName === "OPTION",
    ) as MiniElement[];
  }

  get disabled(): boolean {
    return this.hasAttribute("disabled");
  }

  set disabled(next: boolean) {
    if (next) this.setAttribute("disabled", "");
    else this.removeAttribute("disabled");
  }

  get open(): boolean {
    return this.hasAttribute("open");
  }

  set open(next: boolean) {
    if (next) this.setAttribute("open", "");
    else this.removeAttribute("open");
  }

  showModal(): void {
    if (this.tagName !== "DIALOG") {
      throw new Error(`showModal called on <${this.tagName}>`);
    }
    this.open = true;
  }

  constructor(ownerDocument: MiniDocument | null, tag: string) {
    super(ownerDocument);
    this.tagName = tag.toUpperCase();
    this.nodeName = this.tagName;
    const style: Record<string, unknown> = {};
    this.style = Object.assign(style, {
      setProperty: (key: string, value: string) => {
        style[key] = value;
      },
      removeProperty: (key: string) => {
        delete style[key];
      },
    });
  }

  setAttribute(key: string, value: string): void {
    this.attributes[key] = String(value);
  }

  getAttribute(key: string): string | null {
    return this.attributes[key] ?? null;
  }

  removeAttribute(key: string): void {
    delete this.attributes[key];
  }

  hasAttribute(key: string): boolean {
    return key in this.attributes;
  }

  /** Take focus, as a browser moves it: the document records where it is, the element that held it
   *  hears `focusout`, and this one hears `focusin`, each naming the other. */
  focus(): void {
    const document = this.ownerDocument;
    if (document === null || document.activeElement === this) return;
    const previous = document.activeElement;
    document.activeElement = this;
    if (previous !== null) bubble(previous, "focusout", this);
    bubble(this, "focusin", previous);
  }

  /** Give focus up to nothing, as a browser does when a person clicks outside every control. */
  blur(): void {
    const document = this.ownerDocument;
    if (document === null || document.activeElement !== this) return;
    document.activeElement = null;
    bubble(this, "focusout", null);
  }

  /** Nothing is selected, which react-dom asks of a focused text field on a key. */
  selectionStart = 0;
  selectionEnd = 0;

  /** Nothing is laid out, so nothing scrolls. */
  scrollIntoView(): void {}

  /** Only `:focus-visible` is answered: nothing here has keyboard modality, so it never matches. A
   *  selector this stub cannot answer fails the test rather than guessing. */
  matches(selector: string): boolean {
    if (selector === ":focus-visible") return false;
    throw new Error(`the mini DOM cannot match ${selector}`);
  }

  /** The nearest element at or above this one that `selector` matches, or null. A selector of
   *  another shape than a tag and attribute tests fails the caller rather than guessing. */
  closest(selector: string): MiniElement | null {
    const matches = simpleSelector(selector);
    for (let at: MiniNode | null = this; at !== null; at = at.parentNode) {
      if (at instanceof MiniElement && matches(at)) return at;
    }
    return null;
  }

  /** Where the element lies in the window. Nothing is laid out, so every element is an empty box
   *  at the origin until a test gives it one. */
  box: Box = { left: 0, right: 0, top: 0, bottom: 0 };

  /** The size of what the element shows: the window's, on the document's root element. Nothing is
   *  laid out, so it is unset until a test states it. Unset is not 0: a virtualized list draws
   *  every row in a scroller without a height, and none in one of height 0. */
  clientWidth: number | undefined;
  clientHeight: number | undefined;

  getBoundingClientRect(): Box & { width: number; height: number } {
    const { left, right, top, bottom } = this.box;
    return {
      left,
      right,
      top,
      bottom,
      width: right - left,
      height: bottom - top,
    };
  }
}

/** A box in the window's coordinates. */
export interface Box {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

/** A selector of an optional tag and attribute tests, as in `link[rel="preload"]`, `table` and
 *  `[data-widget]`. */
const SIMPLE_SELECTOR =
  /^([a-z][a-z0-9]*)?((?:\[[a-z-]+(?:="(?:[^"\\]|\\.)*")?\])*)$/i;
const SELECTOR_ATTRIBUTE = /\[([a-z-]+)(?:="((?:[^"\\]|\\.)*)")?\]/gi;

/** Whether an element matches `selector`, which is of the shape of `SIMPLE_SELECTOR`. A selector
 *  of any other shape fails the caller rather than guessing. */
function simpleSelector(selector: string): (element: MiniElement) => boolean {
  const shape = SIMPLE_SELECTOR.exec(selector);
  if (shape === null || selector === "") {
    throw new Error(`the mini DOM cannot match ${selector}`);
  }
  const tagName = shape[1]?.toUpperCase();
  const tests = [...shape[2].matchAll(SELECTOR_ATTRIBUTE)].map(
    ([, name, value]) => ({
      name,
      value: value === undefined ? undefined : unescapeSelectorValue(value),
    }),
  );
  return (element) =>
    (tagName === undefined || element.tagName === tagName) &&
    tests.every(({ name, value }) =>
      value === undefined
        ? element.hasAttribute(name)
        : element.getAttribute(name) === value,
    );
}

/** A quoted selector value as the string it stands for: `\22 ` is the character U+0022, and `\"`
 *  the character after the backslash. */
function unescapeSelectorValue(value: string): string {
  return value.replace(
    /\\(?:([0-9a-f]{1,6}) ?|(.))/gi,
    (_, codePoint: string | undefined, literal: string) =>
      codePoint === undefined
        ? literal
        : String.fromCodePoint(Number.parseInt(codePoint, 16)),
  );
}

/** What the key starts with under which react-dom holds a root on its container: it sets the key
 *  in `createRoot`, and to null in the root's `unmount`. */
const ROOT_KEY_PREFIX = "__reactContainer$";

/** The most places that `uninstall` lists of roots that are still mounted. */
const SITES_SHOWN = 10;

/** Whether a React root is mounted on `element`. */
function holdsRoot(element: MiniElement): boolean {
  return Object.entries(element).some(
    ([key, value]) => key.startsWith(ROOT_KEY_PREFIX) && value !== null,
  );
}

/** Where in a test file the running code was called from, as `file:line:column` from the working
 *  directory: the outermost frame of a test file, which is the test's own line where a helper of
 *  its file made the call. */
function callingTest(): string {
  const frames = (new Error().stack ?? "")
    .split("\n")
    .filter((frame) => /\.test\.tsx?:\d+/.test(frame));
  const outermost = frames[frames.length - 1];
  if (outermost === undefined) return "code outside a test file";
  return outermost
    .replace(/^.*?([^\s(]+\.test\.tsx?:\d+:\d+).*$/, "$1")
    .replace(`${process.cwd()}/`, "");
}

/** The document's body, which records where each of its children was put in it. */
class MiniBody extends MiniElement {
  readonly putAt = new WeakMap<MiniNode, string>();

  override appendChild(child: MiniNode): MiniNode {
    this.putAt.set(child, callingTest());
    return super.appendChild(child);
  }

  override insertBefore(child: MiniNode, before: MiniNode | null): MiniNode {
    if (before !== null) this.putAt.set(child, callingTest());
    return super.insertBefore(child, before);
  }

  /** Drop every child, a container with a mounted root too: what an earlier install left there. */
  empty(): void {
    for (const child of [...this.childNodes]) super.removeChild(child);
  }

  override removeChild(child: MiniNode): MiniNode {
    if (
      findAll(child, (node) => node instanceof MiniElement && holdsRoot(node))
        .length > 0
    ) {
      throw new Error(
        "a container left the document's body while a React root was still mounted in it: unmount the root first",
      );
    }
    return super.removeChild(child);
  }
}

class MiniDocument extends MiniNode {
  head: MiniElement;
  body: MiniBody;
  documentElement: MiniElement;
  activeElement: MiniElement | null = null;
  defaultView: unknown;
  oninput: (() => void) | null = null;

  constructor() {
    super(null);
    this.ownerDocument = this;
    this.nodeType = 9;
    this.nodeName = "#document";
    this.documentElement = this.createElement("html");
    this.head = this.createElement("head");
    this.body = new MiniBody(this, "body");
    this.documentElement.appendChild(this.head);
    this.documentElement.appendChild(this.body);
    this.appendChild(this.documentElement);
  }

  /** Call the listeners this document has for the event's type: an event dispatched on the
   *  document has no node above it to reach. */
  dispatchEvent(event: { type: string }): boolean {
    for (const listener of [...(this.listeners[event.type] ?? [])]) {
      listener(event);
    }
    return true;
  }

  /** The first element that `selector` matches, or null: react-dom asks with a resource hint's,
   *  as in `link[rel="preload"][href="/a.png"]`. A selector of another shape than a tag and
   *  attribute tests fails the caller rather than guessing. */
  querySelector(selector: string): MiniElement | null {
    const matches = simpleSelector(selector);
    const [first] = findAll(
      this,
      (node) => node instanceof MiniElement && matches(node),
    );
    return first instanceof MiniElement ? first : null;
  }

  /** Where each React root that is still mounted in the body was put in the document. */
  mountedRoots(): string[] {
    const sites: string[] = [];
    for (const child of this.body.childNodes) {
      const roots = findAll(
        child,
        (node) => node instanceof MiniElement && holdsRoot(node),
      );
      if (roots.length === 0) continue;
      const site = this.body.putAt.get(child);
      if (site === undefined) {
        throw new Error("a child of the body was put there unrecorded");
      }
      for (const _ of roots) sites.push(site);
    }
    return sites;
  }

  /** Empty the body and leave focus on nothing. The head keeps its resource hints: react-dom
   *  inserts each once in the life of its module, and would not insert a removed one again. */
  emptyBody(): void {
    this.body.empty();
    this.activeElement = null;
  }

  createElement(tag: string): MiniElement {
    return new MiniElement(this, tag);
  }

  createElementNS(_namespace: string, tag: string): MiniElement {
    return new MiniElement(this, tag);
  }

  createTextNode(value: string): MiniText {
    return new MiniText(this, value);
  }
}

/** Dispatch a focus event on `target` to the listeners on it and on each node above it, which is
 *  where React put its own. An element that has left the document reaches none. */
function bubble(
  target: MiniElement,
  type: "focusin" | "focusout",
  relatedTarget: MiniElement | null,
): void {
  const event = {
    type,
    target,
    relatedTarget,
    bubbles: true,
    cancelable: false,
    timeStamp: 0,
    defaultPrevented: false,
    preventDefault() {},
    stopPropagation() {},
    composedPath: () => [],
  };
  for (let at: MiniNode | null = target; at !== null; at = at.parentNode) {
    for (const listener of [...(at.listeners[type] ?? [])]) listener(event);
  }
}

/** Every node beneath and including `node` that `matches`. */
export function findAll(
  node: MiniNode,
  matches: (node: MiniNode) => boolean,
): MiniNode[] {
  const found: MiniNode[] = [];
  const walk = (at: MiniNode) => {
    if (matches(at)) found.push(at);
    for (const child of at.childNodes) walk(child);
  };
  walk(node);
  return found;
}

/** The process's one document, which `react-dom/client` holds from its first load on. */
const processDocument = new MiniDocument();

/** Dispatch a click on `target` to the listeners React put on `root`, as a browser's would reach
 *  them by bubbling. A disabled control (or child of one) suppresses the click, as browsers do. */
export function click(root: MiniNode, target: MiniElement): void {
  for (let at: MiniNode | null = target; at !== null; at = at.parentNode) {
    if (at instanceof MiniElement && at.disabled) return;
  }
  if (target instanceof MiniElement && target.tagName === "INPUT") {
    target.checked = !target.checked;
  }
  const event = {
    type: "click",
    target,
    bubbles: true,
    cancelable: true,
    timeStamp: 0,
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopPropagation() {},
    composedPath: () => [],
  };
  for (const listener of root.listeners.click ?? []) listener(event);
}

/** Move a mouse's pointer onto `target` from outside the page and dispatch `pointerover` to the
 *  listeners React put on `root`, which is what React tells an element's `onPointerEnter` by. */
export function hover(root: MiniNode, target: MiniElement): void {
  const event = {
    type: "pointerover",
    target,
    relatedTarget: null,
    pointerType: "mouse",
    bubbles: true,
    cancelable: true,
    timeStamp: 0,
    defaultPrevented: false,
    preventDefault() {},
    stopPropagation() {},
    composedPath: () => [],
  };
  for (const listener of root.listeners.pointerover ?? []) listener(event);
}

/** Type `value` into `target` and dispatch `input` to the listeners React put on `root`. */
export function input(
  root: MiniNode,
  target: MiniElement,
  value: string,
): void {
  for (let at: MiniNode | null = target; at !== null; at = at.parentNode) {
    if (at instanceof MiniElement && at.disabled) return;
  }
  Object.getOwnPropertyDescriptor(MiniElement.prototype, "value")?.set?.call(
    target,
    value,
  );
  const event = {
    type: "input",
    target,
    bubbles: true,
    cancelable: false,
    timeStamp: 0,
    defaultPrevented: false,
    preventDefault() {},
    stopPropagation() {},
    composedPath: () => [],
  };
  for (const listener of root.listeners.input ?? []) listener(event);
}

/** Choose the option of the select `target` whose value is `value`, and dispatch `change` to the
 *  listeners React put on `root`. Raises where the select offers no such option, which a person
 *  could not choose either. */
export function choose(
  root: MiniNode,
  target: MiniElement,
  value: string,
): void {
  for (let at: MiniNode | null = target; at !== null; at = at.parentNode) {
    if (at instanceof MiniElement && at.disabled) return;
  }
  if (!target.options.some((option) => option.value === value)) {
    throw new Error(`the select offers no option ${JSON.stringify(value)}`);
  }
  Object.getOwnPropertyDescriptor(MiniElement.prototype, "value")?.set?.call(
    target,
    value,
  );
  const event = {
    type: "change",
    target,
    bubbles: true,
    cancelable: false,
    timeStamp: 0,
    defaultPrevented: false,
    preventDefault() {},
    stopPropagation() {},
    composedPath: () => [],
  };
  for (const listener of root.listeners.change ?? []) listener(event);
}

/** Press `key` on `target`, with the modifiers named, and dispatch `keydown` to the listeners React
 *  put on `root`. */
export function press(
  root: MiniNode,
  target: MiniElement,
  key: string,
  modifiers: { metaKey?: boolean; ctrlKey?: boolean } = {},
): void {
  for (let at: MiniNode | null = target; at !== null; at = at.parentNode) {
    if (at instanceof MiniElement && at.disabled) return;
  }
  const event = {
    type: "keydown",
    target,
    key,
    metaKey: modifiers.metaKey ?? false,
    ctrlKey: modifiers.ctrlKey ?? false,
    altKey: false,
    shiftKey: false,
    bubbles: true,
    cancelable: true,
    timeStamp: 0,
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopPropagation() {},
    composedPath: () => [],
  };
  for (const listener of root.listeners.keydown ?? []) listener(event);
}

/** Put a mini DOM on the global object; returns its document and what removes it again. Raises
 *  where the mini DOM is still installed. `uninstall` removes it, and then raises if a React root
 *  is still mounted in the document's body. */
export function install(): { document: MiniDocument; uninstall: () => void } {
  const global = globalThis as Record<string, unknown>;
  const document = processDocument;
  if (global.document === document) {
    throw new Error(
      "the test DOM is still installed: the test file that installed it has not removed it",
    );
  }
  document.emptyBody();
  const added: Record<string, unknown> = {
    document,
    window: globalThis,
    HTMLIFrameElement: class {},
    HTMLElement: MiniElement,
    Node: MiniNode,
    // Lays nothing out, so nothing intersects and nothing reports a size.
    IntersectionObserver: class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
    ResizeObserver: class {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    },
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  if (global.navigator === undefined) added.navigator = { userAgent: "bun" };
  if (global.addEventListener === undefined) added.addEventListener = () => {};
  if (global.removeEventListener === undefined)
    added.removeEventListener = () => {};
  const before = new Map(
    Object.keys(added).map((key) => [
      key,
      Object.getOwnPropertyDescriptor(global, key),
    ]),
  );
  for (const [key, value] of Object.entries(added)) {
    Object.defineProperty(global, key, {
      value,
      configurable: true,
      writable: true,
    });
  }
  document.defaultView = globalThis;
  return {
    document,
    uninstall: () => {
      for (const [key, descriptor] of before) {
        if (descriptor === undefined) delete global[key];
        else Object.defineProperty(global, key, descriptor);
      }
      const mounted = document.mountedRoots();
      if (mounted.length > 0) {
        const listed = mounted.slice(0, SITES_SHOWN);
        throw new Error(
          `the test DOM was removed while ${mounted.length} React root(s) were still mounted in it. ` +
            `${listed.length === mounted.length ? "They" : `The first ${listed.length}`} were put in the document at:\n` +
            `${listed.map((site) => `  ${site}\n`).join("")}` +
            "Unmount each root after the test that rendered it: a timer or a subscription of a " +
            "mounted component that fires once the DOM is gone fails whichever test runs then.",
        );
      }
    },
  };
}
