import * as Tabs from "@radix-ui/react-tabs";
import { LayoutGroup } from "motion/react";
import { createContext, useContext, useId, type ReactNode } from "react";
import { Selection } from "./ListToolbar";

const ActivePanel = createContext("");

type Props<T extends string> = {
  label: string;
  value: T;
  onChange: (next: T) => void;
  options: { value: T; label: ReactNode }[];
  children: ReactNode;
};

export function PanelTabs<T extends string>({ label, value, onChange, options, children }: Props<T>) {
  const id = useId();
  return (
    <Tabs.Root className="ob-panels" value={value} onValueChange={next => onChange(next as T)} activationMode="manual">
      <LayoutGroup id={id}>
        <Tabs.List aria-label={label} className="tabs ob-choices">
          {options.map(option => (
            <Tabs.Trigger key={option.value} value={option.value} className={option.value === value ? "active" : ""}
              onFocus={event => event.currentTarget.scrollIntoView?.({ block: "nearest", inline: "nearest" })}>
              <Selection active={option.value === value}>{option.label}</Selection>
            </Tabs.Trigger>
          ))}
        </Tabs.List>
      </LayoutGroup>
      <ActivePanel.Provider value={value}>{children}</ActivePanel.Provider>
    </Tabs.Root>
  );
}

export function Panel({ value, children }: { value: string; children: ReactNode }) {
  const active = useContext(ActivePanel);
  return <Tabs.Content forceMount value={value} hidden={active !== value}>{children}</Tabs.Content>;
}
