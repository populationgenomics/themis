// What the reads view shows through a change of its width. igv.js lays its tracks out again only
// when the window's size changes, and then keeps the first base it shows and its scale, so the
// stretch ends elsewhere and its middle moves. A change of the pane's width that leaves the
// window's size alone it does not see, and its tracks keep the width they had. So at each change
// of the view's width igv.js is asked for the stretch it showed at the width before, which it
// lays out at the new width with the same middle.
//
// The same holds while igv.js starts: it makes its frames at the width it finds once the genome
// is loaded and treats a later change as above, while its tracks are still loading. So the width
// is watched from before igv.js starts, and a browser whose width changed in that time is asked
// for the stretch it was opened at, whatever it shows by then.

/** What keeping the stretch asks of igv.js's browser. */
export interface StretchBrowser {
  on(
    event: "locuschange",
    handler: (frames: { getLocusString(): string }[]) => void,
  ): void;
  /** Go to the loci, separated by spaces; resolves when the tracks are drawn there. */
  search(loci: string): Promise<unknown>;
}

/** The element igv.js draws in, as far as its width goes. */
export interface Measured {
  /** Its width now, in CSS pixels: 0 while it is not displayed. */
  width(): number;
  /** Call `onChange` whenever the width may have changed. Returns how to stop. */
  observe(onChange: () => void): () => void;
}

/** The keeping of one browser's stretch, begun before igv.js makes the browser. */
export interface StretchKeeper {
  /** Keep `browser`'s stretches from now on: the browser igv.js made, in the element and at
   *  the loci the keeper was begun with. */
  follow(browser: StretchBrowser): void;
  /** Stop watching the width and asking igv.js for anything. */
  stop(): void;
}

/** Keep on screen, through every change of `host`'s width, the stretches a browser showed at the
 *  width before: `opened`, the loci igv.js is about to be started at in `host`, or the ones a
 *  person panned or zoomed to since. The width is watched from this call on, so that a change
 *  while igv.js starts is answered once the browser is there to `follow`. One search runs at a
 *  time, and changes of the width during it are answered by one more, at the width they ended
 *  at. */
export function keepStretch(host: Measured, opened: string): StretchKeeper {
  // The width at which igv.js shows `kept`. Null once the width changed while igv.js started:
  // it then made its frames at one width or the other, and which is not known.
  let width: number | null = host.width();
  let kept = opened;
  let browser: StretchBrowser | null = null;
  let searching = false;
  let stopped = false;

  const follow = async (): Promise<void> => {
    if (browser === null) {
      if (host.width() !== width) width = null;
      return;
    }
    if (searching) return;
    searching = true;
    try {
      // 0 is the width of a view that is not displayed, where igv.js has nothing to lay out.
      while (!stopped && host.width() !== width && host.width() !== 0) {
        width = host.width();
        await browser.search(kept);
      }
    } finally {
      searching = false;
    }
  };
  const onChange = (): void => {
    follow().catch((error: unknown) => {
      console.error("the reads view did not follow its width", error);
    });
  };

  const unobserve = host.observe(onChange);
  return {
    follow(created) {
      browser = created;
      created.on("locuschange", (frames) => {
        // At another width, igv.js reports its own new layout and not a place a person went to.
        if (host.width() !== width) return;
        kept = frames.map((frame) => frame.getLocusString()).join(" ");
      });
      onChange();
    },
    stop() {
      stopped = true;
      unobserve();
    },
  };
}
