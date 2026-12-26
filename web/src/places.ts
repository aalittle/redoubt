import { useEffect, useState } from "react";

/** Where the page is, kept in the address after the "#", so that Back and a reload work. The server
 * never sees it. It comes from outside, so it is only ever compared with names we know. */
export type Place = {
  screen: string;
  part: string | null;
  asked?: string | null; // a question made of listed words, as the names of those words
};

const START = "#/"; // any other "#", such as the skip link's, is not a place

function read(): Place | null {
  if (!window.location.hash.startsWith(START)) return null;
  const [screen = "", part, asked] = window.location.hash
    .slice(START.length)
    .split("/")
    .map((name) => {
      try {
        return decodeURIComponent(name);
      } catch {
        return ""; // half an escape: not a name of ours
      }
    });
  return screen ? { screen, part: part || null, asked: asked || null } : null;
}

const address = ({ screen, part, asked }: Place) =>
  START +
  encodeURIComponent(screen) +
  (part === null && !asked ? "" : `/${encodeURIComponent(part ?? "")}`) +
  (asked ? `/${encodeURIComponent(asked)}` : "");

/** The place, or null for the start. `go` makes a step that Back can take back. */
export function usePlace(): [Place | null, (place: Place) => void] {
  const [place, setPlace] = useState<Place | null>(null);
  useEffect(() => {
    const look = () => {
      const found = read();
      // The start of the page has no "#" at all. Any other "#" leaves the place as it is.
      if (found !== null || window.location.hash === "") setPlace(found);
    };
    look();
    window.addEventListener("hashchange", look);
    return () => window.removeEventListener("hashchange", look);
  }, []);
  const go = (next: Place) => {
    setPlace(next); // now, and not only when the browser says so
    window.location.hash = address(next);
  };
  return [place, go];
}
