import { useEffect, useRef } from "react";
import type { BrainClient } from "../client";
import type { View } from "../routes";
import { registerPageTools } from "./register";
import { brainTools } from "./tools";

type Actions = { navigate: (view: View, record?: string) => void; refresh: () => Promise<void> };

/** Tools exist only while a workspace is open, so signing out removes them. */
export function useWebMcp(client: BrainClient, ready: boolean, actions: Actions) {
  const latest = useRef(actions);
  useEffect(() => { latest.current = actions; });
  useEffect(() => {
    if (!ready) return;
    return registerPageTools(brainTools(client, {
      navigate: (view, record) => latest.current.navigate(view, record),
      refresh: () => latest.current.refresh(),
    }));
  }, [client, ready]);
}
