import airtableLogo from "./assets/app-logos/airtable.svg?no-inline";
import atlassianLogo from "./assets/app-logos/atlassian.svg?no-inline";
import canvaLogo from "./assets/app-logos/canva.svg?no-inline";
import clickupLogo from "./assets/app-logos/clickup.svg?no-inline";
import figmaLogo from "./assets/app-logos/figma.svg?no-inline";
import githubLogo from "./assets/app-logos/github.svg?no-inline";
import googleDriveLogo from "./assets/app-logos/google-drive.svg?no-inline";
import googleLogo from "./assets/app-logos/google.svg?no-inline";
import granolaLogo from "./assets/app-logos/granola.svg?no-inline";
import huggingfaceLogo from "./assets/app-logos/huggingface.svg?no-inline";
import intercomLogo from "./assets/app-logos/intercom.svg?no-inline";
import linearLogo from "./assets/app-logos/linear.svg?no-inline";
import linkedinLogo from "./assets/app-logos/linkedin.svg?no-inline";
import mondayLogo from "./assets/app-logos/monday.svg?no-inline";
import notionLogo from "./assets/app-logos/notion.svg?no-inline";
import onedriveLogo from "./assets/app-logos/onedrive.svg?no-inline";
import paypalLogo from "./assets/app-logos/paypal.svg?no-inline";
import sentryLogo from "./assets/app-logos/sentry.svg?no-inline";
import slackLogo from "./assets/app-logos/slack.svg?no-inline";
import squareLogo from "./assets/app-logos/square.svg?no-inline";
import stripeLogo from "./assets/app-logos/stripe.svg?no-inline";
import todoistLogo from "./assets/app-logos/todoist.svg?no-inline";
import vercelLogo from "./assets/app-logos/vercel.svg?no-inline";
import webflowLogo from "./assets/app-logos/webflow.svg?no-inline";
import xLogo from "./assets/app-logos/x.svg?no-inline";
import zapierLogo from "./assets/app-logos/zapier.svg?no-inline";

const APP_LOGOS: Record<string, string> = {
  airtable: airtableLogo,
  atlassian: atlassianLogo,
  canva: canvaLogo,
  clickup: clickupLogo,
  figma: figmaLogo,
  github: githubLogo,
  "google-drive": googleDriveLogo,
  google: googleLogo,
  granola: granolaLogo,
  huggingface: huggingfaceLogo,
  intercom: intercomLogo,
  linear: linearLogo,
  linkedin: linkedinLogo,
  monday: mondayLogo,
  notion: notionLogo,
  onedrive: onedriveLogo,
  paypal: paypalLogo,
  sentry: sentryLogo,
  slack: slackLogo,
  square: squareLogo,
  stripe: stripeLogo,
  todoist: todoistLogo,
  vercel: vercelLogo,
  webflow: webflowLogo,
  x: xLogo,
  zapier: zapierLogo,
};

export function AppLogo({ logoKey, name }: { logoKey?: string; name: string }) {
  const src = logoKey ? APP_LOGOS[logoKey] : undefined;
  const monogram = name.trim().charAt(0).toUpperCase() || "?";

  return (
    <span className="app-logo">
      {src ? (
        <img src={src} alt="" loading="lazy" decoding="async" />
      ) : (
        <span className="app-logo-monogram" aria-hidden="true">{monogram}</span>
      )}
    </span>
  );
}
