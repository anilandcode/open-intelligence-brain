import { useSyncExternalStore } from "react";

/**
 * Background movement can be paused by anyone (WCAG 2.2.2). The choice is
 * remembered, and reduced motion always wins over it.
 */
const KEY = "brain.motion";
const CHANGE = "brain:motion";
let memory = false;

export function motionPaused(): boolean {
  try { return localStorage.getItem(KEY) === "paused"; } catch { return memory; }
}

export function setMotionPaused(paused: boolean): void {
  memory = paused;
  try { localStorage.setItem(KEY, paused ? "paused" : "on"); } catch { /* Kept in memory. */ }
  window.dispatchEvent(new Event(CHANGE));
}

export function prefersReducedMotion(): boolean {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
}

function subscribe(notify: () => void) {
  window.addEventListener(CHANGE, notify);
  return () => window.removeEventListener(CHANGE, notify);
}

export const useMotionPaused = () => useSyncExternalStore(subscribe, motionPaused, () => false);
