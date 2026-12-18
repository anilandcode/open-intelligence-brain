import type { LucideIcon } from "lucide-react";
import type { View } from "../routes";

export type NavItem = {
  id: View;
  label: string;
  icon: LucideIcon;
  future?: boolean;
};
