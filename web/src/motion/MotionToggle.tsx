import { Pause, Play } from "lucide-react";
import { setMotionPaused, useMotionPaused } from "./preference";

/** Stops background movement. Hidden by CSS when reduced motion is already on. */
export function MotionToggle() {
  const paused = useMotionPaused();
  return (
    <button type="button" className="ob-motion-toggle" onClick={() => setMotionPaused(!paused)}>
      {paused ? <Play size={13} aria-hidden="true"/> : <Pause size={13} aria-hidden="true"/>}
      {paused ? "Resume movement" : "Pause movement"}
    </button>
  );
}
