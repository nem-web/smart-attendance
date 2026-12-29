import { useMutation, useQuery } from "@tanstack/react-query";
import { toast } from "react-hot-toast";
import { useTranslation } from "react-i18next";
import {
  disablePush,
  enablePush,
  loadPush,
} from "../../utils/notificationService";

export default function PushReminderCard() {
  const { t } = useTranslation();
  const { data: push, refetch } = useQuery({
    queryKey: ["push-reminders"],
    queryFn: loadPush,
  });
  const toggle = useMutation({
    mutationFn: () =>
      push.state === "on" ? disablePush() : enablePush(push.publicKey),
    onError: () => toast.error(t("profile.push_card.error")),
    onSettled: () => refetch(),
  });
  const canToggle = push?.state === "on" || push?.state === "off";

  return (
    <div className="bg-[var(--bg-card)] rounded-2xl border border-[var(--border-color)] shadow-sm p-6 flex flex-wrap items-center justify-between gap-4">
      <h4 className="text-base font-bold text-[var(--text-main)]">
        {t("profile.push_card.title")}
      </h4>
      {canToggle && (
        <button
          type="button"
          onClick={() => toggle.mutate()}
          disabled={toggle.isPending}
          className="bg-[var(--action-info-bg)] hover:bg-[var(--action-info-hover)] text-white text-sm font-medium px-4 py-2.5 rounded-xl transition disabled:opacity-60 cursor-pointer"
        >
          {t(`profile.push_card.${push.state === "on" ? "disable" : "enable"}`)}
        </button>
      )}
      {push && !canToggle && (
        <p role="status" className="text-sm text-[var(--text-body)]">
          {t(`profile.push_card.${push.state}`)}
        </p>
      )}
    </div>
  );
}
