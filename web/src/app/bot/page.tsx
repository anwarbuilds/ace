import { PublicInfoCard } from "@/components/auth/PublicInfoCard";

export const metadata = { title: "ace's job reader · ace" };

// What ace's reader is and exactly how it behaves, for site owners and for
// Cloudflare's verified bot review. Every sentence here is what the code does
// (backend/app/polite.py); change them together. No personal details.
export default function BotPage() {
  return (
    <PublicInfoCard title="ace's job reader" back>
      <p>
        ace is a personal job search tool. One person runs it for their own search. Its reader looks at public job
        postings on employers&rsquo; careers sites and job boards, so new roles show up in time to apply. To find those
        boards it also reads a few public lists and employers&rsquo; careers pages, and it fetches a company&rsquo;s
        logo from its public page to show beside its postings. It reads only public pages and public job lists (some
        lists answer only a search request, as the careers page itself sends). It never signs in, never applies and
        never fills in a form.
      </p>
      <p>
        <strong>How to recognize it.</strong> Every request carries the user agent{" "}
        <code>ACE/0.1 (personal job search; +https://ace.opik.net/bot)</code> and is signed with Web Bot Auth (HTTP
        Message Signatures, <code>Signature-Agent: &quot;https://ace.opik.net&quot;</code>). The public key is listed
        at <code>/.well-known/http-message-signatures-directory</code> on this site.
      </p>
      <p>
        <strong>robots.txt.</strong> Before it reads any page on a host, it reads that host&rsquo;s robots.txt (kept
        for at most a day) and follows it: the group naming <code>ACE</code>, otherwise the <code>*</code> group,
        with the longest matching Allow or Disallow rule deciding. It honors <code>Crawl-delay</code>. A host without a
        robots.txt (a 404 or another 4xx answer) has no rules, as RFC 9309 says. If robots.txt cannot be reached (a
        server error, a 429 or no answer), it follows the copy it read within the last 30 days, and without one it
        reads nothing on that host until robots.txt answers.
      </p>
      <p>
        <strong>Content Signals.</strong> Its only use of what it reads is like search: a private list of postings
        shown to its one user with a link back to each posting. If a site&rsquo;s robots.txt says{" "}
        <code>Content-Signal: search=no</code>, it does not read that site. Because it keeps a private copy, it also
        does not read a site that says <code>use=immediate</code>; <code>use=reference</code> fits what it does. It
        never puts what it reads into an AI model and never trains one, so it needs neither <code>ai-input</code> nor{" "}
        <code>ai-train</code>.
      </p>
      <p>
        <strong>Request rate.</strong> At most one request a second to any one site, with all of a site&rsquo;s
        subdomains counted together, and slower when its Crawl-delay asks. Most boards are read every 15 minutes to
        once an hour, with conditional requests where the site supports them, so a board that has not changed
        answers with a short &ldquo;not modified&rdquo;. Logos are fetched only when the user opens a page that shows
        the company, by a separate part that keeps the same limit on its own count, and a found logo is kept for a
        week.
      </p>
      <p>
        <strong>Refusals.</strong> A 401, 403, 405 or 429 answer makes it stop and wait, up to six hours. A 429 or
        503 answer also pauses requests to that whole site for as long as its <code>Retry-After</code> asks (up to a
        day), or a minute when it gives no time, doubling up to an hour while those answers repeat. A bot check stops
        all reading on that site, logos included, for at least a day. When it happens again the stop doubles, up to
        30 days, except on Workday&rsquo;s sites, which are asked again once a day. A restart keeps the stop. It never
        retries a bot check sooner and never uses proxies, other addresses or a browser disguise.
      </p>
      <p>
        <strong>What it does with what it reads.</strong> It keeps a private copy of each posting (title, place, dates
        and description) only to check whether the role fits its one user and to show it to them, always with a link
        back to the employer&rsquo;s own posting, where they read it and apply. It never republishes, shares or sells
        postings, never makes them public or searchable by others, and never uses them to train AI models. It decides
        with fixed rules; no AI model reads the postings.
      </p>
      <p>
        To keep it off your site, add <code>User-agent: ACE</code> and <code>Disallow: /</code> to your robots.txt.
        It stops within a day.
      </p>
    </PublicInfoCard>
  );
}
