// The least DOM react-dom's client renderer needs, for a test that mounts a component and changes
// its props: nodes, text, attributes and listeners, and nothing it does not call. `install` puts it
// on the global object and returns what takes it off again.
//
// The process has one document. `react-dom/client` keeps the document it is first loaded under for
// as long as its module lives, and its resource dispatcher (`preload` and the like) stays on
// `react-dom` with it, where a server render in a later test file reaches it. So `install` hands
// out the same document every time, and that document answers a resource hint.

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

  /** Take focus: the document records it, so a test can ask where focus went. */
  focus(): void {
    if (this.ownerDocument !== null) this.ownerDocument.activeElement = this;
  }

  /** Only `:focus-visible` is answered: nothing here has keyboard modality, so it never matches. A
   *  selector this stub cannot answer fails the test rather than guessing. */
  matches(selector: string): boolean {
    if (selector === ":focus-visible") return false;
    throw new Error(`the mini DOM cannot match ${selector}`);
  }

  /** Nothing is laid out, so every element measures as an empty box at the origin. */
  getBoundingClientRect(): {
    width: number;
    height: number;
    top: number;
    left: number;
  } {
    return { width: 0, height: 0, top: 0, left: 0 };
  }
}

/** The one shape of selector react-dom asks a document with, for a resource hint: a tag and
 *  attribute tests, as in `link[rel="preload"][href="/a.png"]`. */
const HINT_SELECTOR =
  /^([a-z][a-z0-9]*)((?:\[[a-z-]+(?:="(?:[^"\\]|\\.)*")?\])*)$/i;
const HINT_ATTRIBUTE = /\[([a-z-]+)(?:="((?:[^"\\]|\\.)*)")?\]/gi;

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

class MiniDocument extends MiniNode {
  head: MiniElement;
  body: MiniElement;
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
    this.body = this.createElement("body");
    this.documentElement.appendChild(this.head);
    this.documentElement.appendChild(this.body);
    this.appendChild(this.documentElement);
  }

  /** The first element a resource hint's selector matches, or null. A selector of any other shape
   *  fails the caller rather than guessing. */
  querySelector(selector: string): MiniElement | null {
    const shape = HINT_SELECTOR.exec(selector);
    if (shape === null) {
      throw new Error(`the mini DOM cannot match ${selector}`);
    }
    const tagName = shape[1].toUpperCase();
    const tests = [...shape[2].matchAll(HINT_ATTRIBUTE)].map(
      ([, name, value]) => ({
        name,
        value: value === undefined ? undefined : unescapeSelectorValue(value),
      }),
    );
    const [first] = findAll(
      this,
      (node) =>
        node instanceof MiniElement &&
        node.tagName === tagName &&
        tests.every(({ name, value }) =>
          value === undefined
            ? node.hasAttribute(name)
            : node.getAttribute(name) === value,
        ),
    );
    return first instanceof MiniElement ? first : null;
  }

  /** Empty the body and leave focus on nothing. The head keeps its resource hints: react-dom
   *  inserts each once in the life of its module, and would not insert a removed one again. */
  emptyBody(): void {
    for (const child of [...this.body.childNodes]) this.body.removeChild(child);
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

/** Put a mini DOM on the global object; returns its document and what removes it again. */
export function install(): { document: MiniDocument; uninstall: () => void } {
  const global = globalThis as Record<string, unknown>;
  const document = processDocument;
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
    },
  };
}
