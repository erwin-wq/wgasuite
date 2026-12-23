import { useCallback, useEffect, useRef, useState } from "react";

import type { GoogleWorkspaceUser } from "../../../types";
import {
  OFFBOARDING_STEP_IDS,
  type OffboardingStepId,
  type OffboardingStepState,
  type OffboardingStepStates
} from "./offboardingContract";
import {
  delegatesFor,
  loadingStep,
  readDelegatesStep,
  readGroupsStep,
  readLicenseStep,
  readSecuritySteps,
  readUserSteps,
  settleDelegates
} from "./offboardingReads";
import { refusalReason, type OffboardingContext } from "./offboardingRefusals";

type ReadId = "user" | "delegates" | "security" | "groups" | "license";

const ALL_READS: readonly ReadId[] = ["user", "delegates", "security", "groups", "license"];

const READ_STEPS: Record<ReadId, readonly OffboardingStepId[]> = {
  user: ["suspend", "org_unit"],
  delegates: ["delegates"],
  security: ["apps", "app_passwords"],
  groups: ["groups"],
  license: ["license"]
};

const STEP_READ: Record<OffboardingStepId, ReadId> = {
  delegates: "delegates",
  suspend: "user",
  apps: "security",
  app_passwords: "security",
  groups: "groups",
  org_unit: "user",
  license: "license"
};

/** What a confirmed change in a step can affect. Google may assign licenses by organizational unit. */
const CHANGE_READS: Record<OffboardingStepId, readonly ReadId[]> = {
  delegates: ["delegates"],
  suspend: ["user", "delegates"],
  apps: ["security"],
  app_passwords: ["security"],
  groups: ["groups"],
  org_unit: ["user", "license"],
  license: ["license"]
};

function loadingStates(ids: readonly OffboardingStepId[]): Partial<OffboardingStepStates> {
  return Object.fromEntries(ids.map((id) => [id, loadingStep(id)]));
}

/**
 * Reads every step independently. A newer read of the same kind, another user or an unmount aborts
 * the running one, and its late answer is ignored.
 */
export function useOffboardingSteps(organizationId: string, context: OffboardingContext) {
  const latestContext = useRef(context);
  useEffect(() => {
    latestContext.current = context;
  });
  const [user, setUser] = useState<GoogleWorkspaceUser | null>(null);
  const [steps, setSteps] = useState<OffboardingStepStates>(
    () => loadingStates(OFFBOARDING_STEP_IDS) as OffboardingStepStates
  );
  const latestUser = useRef<GoogleWorkspaceUser | null>(null);
  const controllers = useRef<Partial<Record<ReadId, AbortController>>>({});
  /** The unit first read per user on this page visit. Deliberately never stored. */
  const firstPaths = useRef(new Map<string, string>());

  /** Time of the read that proved that there are no delegates. Never stored either. */
  const delegatesProvenAt = useRef<string | null>(null);
  /** A read that overlaps with a delegate change proves nothing about the state after it. */
  const delegateChange = useRef({ count: 0, isOpen: false });

  const abortAll = useCallback(() => {
    for (const controller of Object.values(controllers.current)) controller.abort();
    controllers.current = {};
  }, []);

  /** Panels report their reset while the page unmounts; that must not start new reads. */
  const isActive = useRef(false);

  useEffect(() => {
    isActive.current = true;
    return () => {
      isActive.current = false;
      abortAll();
    };
  }, [abortAll]);

  /** Resolves with the fresh user, or null when that read failed, was replaced or was not asked. */
  const runReads = useCallback(
    async (reads: readonly ReadId[]): Promise<GoogleWorkspaceUser | null> => {
      const target = latestUser.current;
      if (!target || !isActive.current) return null;

      async function run(read: ReadId, user: GoogleWorkspaceUser): Promise<GoogleWorkspaceUser | null> {
        controllers.current[read]?.abort();
        const controller = new AbortController();
        controllers.current[read] = controller;
        setSteps((current) => ({ ...current, ...loadingStates(READ_STEPS[read]) }));

        const { signal } = controller;
        let results: readonly OffboardingStepState[];
        let freshUser: GoogleWorkspaceUser | null = null;
        if (read === "user") {
          const firstPath = firstPaths.current.get(user.id) ?? null;
          const result = await readUserSteps(
            organizationId,
            user.id,
            firstPath,
            signal,
            latestContext.current
          );
          results = result.steps;
          freshUser = result.user;
        } else if (read === "security") {
          results = await readSecuritySteps(organizationId, user, signal, latestContext.current);
        } else if (read === "delegates") {
          const changesBefore = delegateChange.current.count;
          const result = await readDelegatesStep(organizationId, user.id, signal);
          if (controllers.current[read] !== controller) return null;
          const settled = settleDelegates(
            result,
            delegatesProvenAt.current,
            latestUser.current?.suspended === true
          );
          const { count, isOpen } = delegateChange.current;
          delegatesProvenAt.current = isOpen || count !== changesBefore ? null : settled.provenAt;
          results = [settled.step];
        } else if (read === "groups") {
          results = [await readGroupsStep(organizationId, user, signal)];
        } else {
          results = [await readLicenseStep(organizationId, user, signal, latestContext.current)];
        }
        if (controllers.current[read] !== controller) return null;

        setSteps((current) => ({
          ...current,
          ...Object.fromEntries(results.map((result) => [result.id, result]))
        }));
        if (!freshUser) return null;

        if (freshUser.org_unit_path && !firstPaths.current.has(freshUser.id)) {
          firstPaths.current.set(freshUser.id, freshUser.org_unit_path);
        }
        const previous = latestUser.current;
        latestUser.current = freshUser;
        setUser(freshUser);
        // These steps were judged with the older account details.
        for (const [read, id] of [["security", "apps"], ["license", "license"]] as const) {
          if (
            previous &&
            refusalReason(id, previous, latestContext.current) !==
              refusalReason(id, freshUser, latestContext.current)
          ) {
            void run(read, freshUser);
          }
        }
        if (
          previous &&
          // After a reactivation the old proof no longer counts, so a running read is replaced too.
          (!reads.includes("delegates") || !freshUser.suspended) &&
          (previous.suspended !== freshUser.suspended || previous.archived !== freshUser.archived)
        ) {
          void run("delegates", freshUser);
        }
        return freshUser;
      }

      const results = reads.map((read) => run(read, target));
      return reads.includes("user") ? results[reads.indexOf("user")] : null;
    },
    [organizationId]
  );

  const forgetDelegates = useCallback(() => {
    delegatesProvenAt.current = null;
    delegateChange.current.isOpen = false;
  }, []);

  const start = useCallback(
    (nextUser: GoogleWorkspaceUser) => {
      abortAll();
      forgetDelegates();
      if (nextUser.org_unit_path && !firstPaths.current.has(nextUser.id)) {
        firstPaths.current.set(nextUser.id, nextUser.org_unit_path);
      }
      latestUser.current = nextUser;
      setUser(nextUser);
      void runReads(ALL_READS);
    },
    [abortAll, forgetDelegates, runReads]
  );

  const stop = useCallback(() => {
    abortAll();
    forgetDelegates();
    latestUser.current = null;
    setUser(null);
    setSteps(loadingStates(OFFBOARDING_STEP_IDS) as OffboardingStepStates);
  }, [abortAll, forgetDelegates]);

  const refreshAll = useCallback(() => void runReads(ALL_READS), [runReads]);
  const refreshStep = useCallback((id: OffboardingStepId) => void runReads([STEP_READ[id]]), [runReads]);
  const refreshAfterChange = useCallback(
    (id: OffboardingStepId) => runReads(CHANGE_READS[id]),
    [runReads]
  );

  /** Must be told when a delegate change is submitted and when it is settled. */
  const trackDelegateChange = useCallback((isOpen: boolean) => {
    delegateChange.current.isOpen = isOpen;
    if (!isOpen) return;
    delegateChange.current.count += 1;
    delegatesProvenAt.current = null;
  }, []);

  return {
    user,
    steps: { ...steps, delegates: delegatesFor(user, steps.delegates) },
    trackDelegateChange,
    start,
    stop,
    refreshAll,
    refreshStep,
    refreshAfterChange
  };
}
