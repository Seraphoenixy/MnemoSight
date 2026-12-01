// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MemoryDefenseSection } from "@/components/memory-defense-section";

const { getBankConfig, updateBankConfig, translate } = vi.hoisted(() => ({
  getBankConfig: vi.fn(),
  updateBankConfig: vi.fn(),
  translate: (key: string) => key,
}));
vi.mock("@/lib/api", () => ({ client: { getBankConfig, updateBankConfig } }));
vi.mock("next-intl", () => ({ useTranslations: () => translate }));

afterEach(cleanup);

it("saves the latest policy after an earlier save finishes", async () => {
  const disabled = { memory_defense: { enabled: false, rules: [] } };
  const enabled = { memory_defense: { enabled: true, rules: [] } };
  const pending = Promise.withResolvers<{ config: typeof enabled }>();
  getBankConfig.mockResolvedValue({ config: disabled });
  updateBankConfig.mockReturnValueOnce(pending.promise).mockResolvedValueOnce({ config: disabled });
  render(<MemoryDefenseSection bankId="bank" />);
  const [master] = await screen.findAllByRole("switch");
  fireEvent.click(master);
  await waitFor(() => expect(updateBankConfig).toHaveBeenNthCalledWith(1, "bank", enabled), {
    timeout: 2000,
  });

  fireEvent.click(master);
  await new Promise((resolve) => setTimeout(resolve, 900));
  expect(updateBankConfig).toHaveBeenCalledTimes(1);

  await act(() => pending.resolve({ config: enabled }));
  await waitFor(() => expect(updateBankConfig).toHaveBeenNthCalledWith(2, "bank", disabled), {
    timeout: 2000,
  });
});
