"use client";

import { useEffect } from "react";
import { BankSelector } from "@/components/bank-selector";
import { BanksOverview } from "@/components/banks-overview";
import { useBank } from "@/lib/bank-context";
import { useFeatures } from "@/lib/features-context";

export function DashboardPage() {
  const { setCurrentBank, loadBanks } = useBank();
  const { refreshFeatures } = useFeatures();

  useEffect(() => {
    setCurrentBank(null);
    void refreshFeatures();
    void loadBanks();
  }, [setCurrentBank, refreshFeatures, loadBanks]);

  return (
    <div className="min-h-dvh bg-background flex flex-col">
      <BankSelector />
      <BanksOverview />
    </div>
  );
}
