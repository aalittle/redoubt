// What moving a pack's sliders comes to. No React here, so tests/test_what_if.py can run it as it is.
// It says how much and how often, and never whether that is good.

import type { Block } from "./api";

export type Sliders = Extract<Block, { type: "sliders" }>;
export type Slider = Sliders["sliders"][number];
/** Where each slider that was moved is now, by its label. */
export type Moved = Readonly<Record<string, number>>;

/** An amount in the pack's unit, with no fractions: a guess that shows cents looks exact. */
export const amount = (block: Sliders, size: number) =>
  `${block.names.unit}${Math.round(Math.abs(size)).toLocaleString("en-US")}`;

/** The nearest place the slider can stand. Only for drawing: until it is moved, `start` counts. */
export const place = (slider: Slider, moved: Moved) =>
  moved[slider.label] ?? Math.min(slider.top, Math.round(slider.start.size / slider.step) * slider.step);

const changed = (block: Sliders, moved: Moved) => block.sliders.filter((slider) => slider.label in moved);

/** The change to one amount, as many times as the pack says, for all that were moved. */
export const difference = (block: Sliders, moved: Moved) =>
  changed(block, moved).reduce((sum, slider) => sum + (place(slider, moved) - slider.start.size) * block.times, 0);

export function said(block: Sliders, moved: Moved): string {
  const those = changed(block, moved);
  const first = those[0];
  if (!first) return `Move a slider to see what it comes to ${block.names.all}.`;
  const what =
    those.length === 1
      ? `${first.label} at ${amount(block, place(first, moved))} ${block.names.each}`
      : `These ${those.length} changes`;
  const by = difference(block, moved);
  if (Math.round(by) === 0) return `${what}: no difference ${block.names.all}.`;
  return `${what}: ${amount(block, by)} ${by < 0 ? "less" : "more"} ${block.names.all}.`;
}

/** How often each one that was moved has really been there before. */
export const before = (block: Sliders, moved: Moved): string[] =>
  changed(block, moved).map((slider) => {
    const now = place(slider, moved);
    const less = now < slider.start.size;
    const times = slider.past.filter((point) => (less ? point.size <= now : point.size >= now)).length;
    const often = times === 0 ? "none" : `${times}`;
    return `${slider.label} was ${amount(block, now)} or ${less ? "less" : "more"} in ${often} of the last ${slider.past.length} ${block.names.past}.`;
  });
