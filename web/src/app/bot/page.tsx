import { PublicInfoCard } from "@/components/auth/PublicInfoCard";

export const metadata = { title: "ace's job reader · ace" };

// What ace's reader is and how it behaves, for site owners and for
// Cloudflare's verified bot review. No personal details.
export default function BotPage() {
  return (
    <PublicInfoCard title="ace's job reader" back>
      <p>
        ace is a personal job search tool. One person runs it for their own search. Its reader looks at public job
        postings on employers&rsquo; careers sites and job boards, so new roles show up in time to apply.
      </p>
      <p>
        It sends the user agent <code>ACE/0.1 (personal career-intelligence project)</code>. Its requests to
        Workday careers sites are signed with Web Bot Auth (HTTP Message Signatures); the public keys are listed at{" "}
        <code>/.well-known/http-message-signatures-directory</code> on this site.
      </p>
      <p>
        It reads only public pages and public job lists. It never signs in, never applies and never sends a form.
      </p>
      <p>
        It follows robots.txt and reads each board a few times an hour at most, at one steady pace. A 401, 403, 405
        or 429 answer or a bot check makes it stop and wait. It never retries a bot check and never uses proxies,
        other addresses or a browser disguise.
      </p>
      <p>
        To keep it off your site, add <code>User-agent: ACE</code> and <code>Disallow: /</code> to your robots.txt.
      </p>
    </PublicInfoCard>
  );
}
