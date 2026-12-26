// What is wrong when nothing on the page can work, and what still does. No React here, so
// tests/test_trouble.py can run it as it is.

/** "stopped": no reply at all. "database": Redoubt runs, and can't open the records. "unsure": it
 * went while something was being saved, so nobody knows yet whether it was. */
export type Trouble = "stopped" | "database" | "unsure";

export const isTrouble = (value: unknown): value is Trouble =>
  value === "stopped" || value === "database" || value === "unsure";

/** What stands after one more request. "unsure" stays until the person has looked: a page that
 * loads again by itself does not tell them that something may be there twice. */
export function next(now: Trouble | null, found: Trouble | null): Trouble | null {
  return now === "unsure" ? now : found;
}

export type Words = { title: string; still: string; todo: string; button: string };

export const WORDS: Record<Trouble, Words> = {
  stopped: {
    title: "Redoubt has stopped on this computer",
    still: "You can still read what is on this page. I can’t save, answer or look for anything new.",
    todo: "Start it again with “uv run redoubt web” in a terminal, then press the button.",
    button: "It’s running again",
  },
  database: {
    title: "I can’t open your records",
    still:
      "So I can’t tell you if anything is waiting for you. Nothing was changed. You can still read what is already on this page.",
    todo: "Open Docker Desktop, run “docker compose up -d” in a terminal, then press the button.",
    button: "Look again",
  },
  unsure: {
    title: "I don’t know if that was saved",
    still:
      "The connection went while I was saving. You can still read this page. Please don’t press the same thing again yet.",
    todo: "Press the button. I’ll read your records again, and the page will show what is there.",
    button: "Look again",
  },
};

/** Said once the page has read everything again. */
export const BACK: Record<Trouble, string> = {
  stopped: "Redoubt is running again.",
  database: "I can open your records again.",
  unsure: "I have read your records again. What you see now is what was saved.",
};
