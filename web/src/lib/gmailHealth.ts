// INB-02: what the sidebar, Inbox and Coverage say when ACE stops reading Gmail.
// The API decides the status (backend/app/inbox/health.py); this only words it,
// so all three places say the same thing.
import { clock, dateTime, parseDate } from "./format";

export type GmailHealthStatus =
  | "ok"
  | "stopped"
  | "checks_stopped"
  | "failing"
  | "paused"
  | "manual"
  | "not_connected"
  | "not_set_up";

export interface GmailHealth {
  status: GmailHealthStatus;
  attention: boolean;
  tone: "ok" | "warn" | "stop" | "off";
  last_good_check_at: string | null;
  reason: string | null;
}

function sameDay(a: Date, b: Date, tz?: string): boolean {
  return a.toLocaleDateString("en-CA", { timeZone: tz }) === b.toLocaleDateString("en-CA", { timeZone: tz });
}

/** "1:57 PM" today, "Dec 14, 1:57 PM" on another day. */
export function gmailWhen(iso: string | null, tz?: string, now: number = Date.now()): string {
  const moment = parseDate(iso);
  if (!moment) return "";
  return sameDay(moment, new Date(now), tz) ? clock(moment, tz) : dateTime(iso, tz);
}

/** "today, 1:57 PM" or "Dec 14, 1:57 PM", for the last good check. */
function lastCheck(iso: string | null, tz?: string, now: number = Date.now()): string {
  const moment = parseDate(iso);
  if (!moment) return "";
  return sameDay(moment, new Date(now), tz) ? `today, ${clock(moment, tz)}` : dateTime(iso, tz);
}

export interface GmailNotice {
  headline: string;
  detail: string;
  meta: string;
  primary: "reconnect" | "check";
  secondary: "reconnect" | null;
}

/** The message at the top of Inbox when Gmail stopped, or null when Inbox keeps its usual line. */
export function gmailNotice(health: GmailHealth | null | undefined, tz?: string, now: number = Date.now()): GmailNotice | null {
  if (!health) return null;
  const at = gmailWhen(health.last_good_check_at, tz, now);
  const meta = health.last_good_check_at ? `Last good check: ${lastCheck(health.last_good_check_at, tz, now)}.` : "";
  if (health.status === "stopped") {
    const reason = health.reason ?? "Google refused ACE's saved Gmail connection.";
    return {
      headline: at ? `Gmail stopped after ${at}` : "Gmail stopped",
      detail: at
        ? `${reason} Job emails that arrived after ${at} are not in ACE yet. Reconnect to bring them in; nothing already saved is lost.`
        : `${reason} New job emails are not reaching ACE. Reconnect to bring them in; nothing already saved is lost.`,
      meta,
      primary: "reconnect",
      secondary: null,
    };
  }
  if (health.status === "checks_stopped") {
    return {
      headline: at ? `Gmail checks stopped at ${at}` : "Gmail checks have not started",
      detail: at
        ? `ACE has not checked your email since ${at}, and Google reported no problem. Check now; if it fails again, reconnect.`
        : "ACE has not checked your email yet, and Google reported no problem. Check now; if it fails again, reconnect.",
      meta,
      primary: "check",
      secondary: "reconnect",
    };
  }
  if (health.status === "failing") {
    return {
      headline: "Gmail keeps failing to answer",
      detail: at
        ? `Every check since ${at} failed with a temporary error from Google. ACE keeps trying by itself. Reconnect only if this lasts.`
        : "Every check so far failed with a temporary error from Google. ACE keeps trying by itself. Reconnect only if this lasts.",
      meta,
      primary: "check",
      secondary: null,
    };
  }
  return null;
}

function minutesAgo(iso: string | null, now: number): string {
  const moment = parseDate(iso);
  if (!moment) return "Not checked yet";
  const minutes = Math.floor((now - moment.getTime()) / 60_000);
  if (minutes < 1) return "Checked just now";
  if (minutes < 60) return `Checked ${minutes} minute${minutes === 1 ? "" : "s"} ago`;
  const hours = Math.floor(minutes / 60);
  return `Checked ${hours} hour${hours === 1 ? "" : "s"} ago`;
}

export interface GmailLine {
  text: string;
  link: string | null;
}

/** The Gmail line on Coverage, Sources. */
export function gmailLine(health: GmailHealth | null | undefined, tz?: string, now: number = Date.now()): GmailLine {
  if (!health) return { text: "Could not be checked just now. Refresh to try again.", link: null };
  const at = gmailWhen(health.last_good_check_at, tz, now);
  switch (health.status) {
    case "stopped":
      return { text: `${at ? `Stopped after ${at}` : "Stopped"}: ${health.reason ?? "Google refused ACE's saved Gmail connection."}`, link: "Reconnect in Inbox" };
    case "checks_stopped":
      return { text: at ? `Checks stopped at ${at}: ACE has not read your email since then.` : "Checks have not started yet.", link: "Open Inbox" };
    case "failing":
      return { text: `${at ? `Failing since ${at}` : "Failing"}: Google keeps answering with a temporary error. ACE keeps trying.`, link: "Open Inbox" };
    case "paused":
      return { text: "Paused: ACE is not reading new email.", link: "Resume in Inbox" };
    case "manual":
      return { text: "Read only when you press Sync now in Inbox.", link: null };
    case "not_connected":
      return { text: "Not connected.", link: "Connect in Inbox" };
    case "not_set_up":
      return { text: "Not set up on this server.", link: null };
    default:
      return { text: minutesAgo(health.last_good_check_at, now), link: null };
  }
}

/** The sidebar dot's label, or null when Gmail needs nothing. */
export function gmailDotLabel(health: GmailHealth | null | undefined): string | null {
  if (!health?.attention) return null;
  if (health.status === "paused") return "Gmail reading is paused";
  if (health.status === "failing") return "Gmail keeps failing to answer";
  return "Gmail stopped: needs attention";
}
