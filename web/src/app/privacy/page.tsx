import { PublicInfoCard } from "@/components/auth/PublicInfoCard";

export const metadata = { title: "Privacy · ace" };

export default function PrivacyPage() {
  return (
    <PublicInfoCard title="Privacy Policy" back>
      <p>ace keeps career data inside the owner-only workspace. Access requires an authenticated owner session.</p>
      <p>Extension access uses a separate paired token that the owner can revoke from Settings.</p>
      <p>
        ace also keeps a private copy of public job postings it reads from employers&rsquo; sites, shown only to the
        owner. How its reader behaves is described at <a href="/bot">ace.opik.net/bot</a>.
      </p>
    </PublicInfoCard>
  );
}
