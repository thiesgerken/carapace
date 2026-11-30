"use client";

import { useEffect, useState } from "react";

import { fetchSkillsConfig, saveSkillConfig, type KnowledgeSkillsConfig, type SkillConfigValue } from "@/lib/api";

const POLL_MS = 2000;

export interface SkillsConfig {
  config: KnowledgeSkillsConfig | null;
  error: string | null;
  /** The skill whose change is being committed. */
  saving: string | null;
  save: (
    name: string,
    enable: boolean,
    settings: Record<string, SkillConfigValue | null>,
    credentials: Record<string, string | null>,
  ) => Promise<void>;
  /** Read it again, after a commit that changed skills/flake.nix or config.json elsewhere (an install). */
  reload: () => Promise<void>;
}

/** skills/config.json with what every skill declares, and saving one skill's entry, as the settings forms need it. */
export function useSkillsConfig(server: string): SkillsConfig {
  const [config, setConfig] = useState<KnowledgeSkillsConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    fetchSkillsConfig(server)
      .then((next) => !cancelled && setConfig(next))
      .catch((err) => !cancelled && setError(err instanceof Error ? err.message : String(err)));
    return () => {
      cancelled = true;
    };
  }, [server]);

  // A saved change is evaluated again: follow it, so Nix's verdict on the values shows up.
  useEffect(() => {
    if (!config?.skills.some((skill) => skill.state === "building")) return;
    const timer = window.setTimeout(async () => {
      try {
        setConfig(await fetchSkillsConfig(server));
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      }
    }, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [config, server]);

  async function save(
    name: string,
    enable: boolean,
    settings: Record<string, SkillConfigValue | null>,
    credentials: Record<string, string | null>,
  ) {
    if (!config) return;
    setError(null);
    setSaving(name);
    try {
      setConfig(await saveSkillConfig(server, name, { base: config.base, enable, settings, credentials }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(null);
    }
  }

  async function reload() {
    try {
      setConfig(await fetchSkillsConfig(server));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return { config, error, saving, save, reload };
}
