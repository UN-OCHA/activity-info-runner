import {
  Button,
  Card,
  HTMLTable,
  NonIdealState,
  Spinner,
} from "@blueprintjs/core";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  Group,
  Panel,
  Separator,
  usePanelCallbackRef,
} from "react-resizable-panels";
import AppNavbar from "../components/app-navbar";
import ChangesetPanel from "../components/changeset-panel";
import CreateSnapshotDialog from "../components/create-snapshot-dialog";
import type { SnapshotMetadata } from "../types";
import { API_BASE, queryClient, toaster } from "../utils";

export default function Snapshots() {
  const [selectedRun, setSelectedRun] = useState<
    { workflowId: string; runId: string } | undefined
  >(undefined);
  const [resultsPanelRef, setResultsPanelRef] = usePanelCallbackRef();

  const { data, isLoading } = useQuery({
    queryKey: ["snapshots"],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/snapshots`);
      return (await res.json()) as SnapshotMetadata[];
    },
  });

  return (
    <div className="flex flex-col h-screen">
      <AppNavbar action={<CreateSnapshotDialog />} />
      <Group orientation="horizontal" className="flex-1 min-h-0">
        <Panel minSize={30}>
          <div className="flex-1 overflow-auto p-4 h-full">
            {isLoading ? (
              <div className="flex justify-center p-8">
                <Spinner />
              </div>
            ) : data && data.length > 0 ? (
              <Card className="p-0!">
                <HTMLTable interactive striped className="w-full">
                  <thead>
                    <tr>
                      <th>Database</th>
                      <th>Description</th>
                      <th>Timestamp</th>
                      <th className="text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.map((snapshot) => (
                      <SnapshotRow
                        key={snapshot.id}
                        snapshot={snapshot}
                        onRunStarted={(workflowId, runId) =>
                          setSelectedRun({ workflowId, runId })
                        }
                      />
                    ))}
                  </tbody>
                </HTMLTable>
              </Card>
            ) : (
              <NonIdealState
                title="No snapshots found"
                description="Create your first database snapshot to see it here"
                icon="camera"
                className="h-full"
              />
            )}
          </div>
        </Panel>
        <Separator className="border border-gray-200" />
        <Panel
          className="flex flex-col min-h-0"
          panelRef={setResultsPanelRef}
          minSize={30}
          collapsedSize={0}
          collapsible
        >
          {selectedRun ? (
            <div className="flex flex-col h-full">
              <div className="flex flex-row justify-between items-center p-2 border-b border-gray-200">
                <h3 className="bp5-heading mb-0! text-sm!">Restore Results</h3>
                <Button
                  icon="cross"
                  variant="minimal"
                  small
                  onClick={() => setSelectedRun(undefined)}
                />
              </div>
              <div className="flex-1 overflow-auto">
                <ChangesetPanel
                  workflowId={selectedRun.workflowId}
                  runId={selectedRun.runId}
                  panelRef={resultsPanelRef}
                />
              </div>
            </div>
          ) : (
            <NonIdealState
              title="No restore results"
              icon="info-sign"
              description="Perform a dry run restore to see the changes here"
            />
          )}
        </Panel>
      </Group>
    </div>
  );
}

function SnapshotRow({
  snapshot,
  onRunStarted,
}: {
  snapshot: SnapshotMetadata;
  onRunStarted: (workflowId: string, runId: string) => void;
}) {
  const { mutate: restoreMutate, isPending: isRestoring } = useMutation({
    mutationFn: async (dryRun: boolean) => {
      const res = await fetch(`${API_BASE}/snapshots/${snapshot.id}/restore`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          target_database_id: snapshot.database_id,
          dry_run: dryRun,
        }),
      });
      if (!res.ok) throw new Error("Failed to start restoration");
      return (await res.json()) as { workflow_id: string; run_id: string };
    },
    onSuccess: (data) => {
      onRunStarted(data.workflow_id, data.run_id);
      toaster.show({
        message: "Restoration workflow started",
        intent: "success",
        icon: "history",
      });
    },
    onError: () => {
      toaster.show({
        message: "Failed to start restoration",
        intent: "danger",
        icon: "error",
      });
    },
  });

  const { mutate: deleteMutate, isPending: isDeleting } = useMutation({
    mutationFn: async () => {
      const res = await fetch(`${API_BASE}/snapshots/${snapshot.id}`, {
        method: "DELETE",
      });
      if (!res.ok) throw new Error("Failed to delete snapshot");
      return res.json();
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["snapshots"] });
      toaster.show({
        message: "Snapshot deleted",
        intent: "success",
        icon: "trash",
      });
    },
    onError: () => {
      toaster.show({
        message: "Failed to delete snapshot",
        intent: "danger",
        icon: "error",
      });
    },
  });

  return (
    <tr>
      <td>
        <div className="font-bold">{snapshot.database_label}</div>
        <div className="bp5-text-muted bp5-text-small">
          {snapshot.database_id}
        </div>
      </td>
      <td>{snapshot.description || "No description"}</td>
      <td>{new Date(snapshot.timestamp).toLocaleString()}</td>
      <td className="text-right">
        <div className="flex flex-row gap-2 justify-end">
          <Button
            icon="eye-open"
            text="Dry run restore"
            small
            loading={isRestoring}
            onClick={() => restoreMutate(true)}
          />
          <Button
            icon="history"
            text="Restore"
            intent="danger"
            small
            loading={isRestoring}
            onClick={() => {
              if (
                confirm(
                  `Are you sure you want to restore ${snapshot.database_label}? This will overwrite existing data.`,
                )
              ) {
                restoreMutate(false);
              }
            }}
          />
          <Button
            icon="trash"
            intent="danger"
            variant="minimal"
            small
            loading={isDeleting}
            onClick={() => {
              if (
                confirm(
                  `Are you sure you want to delete this snapshot of ${snapshot.database_label}?`,
                )
              ) {
                deleteMutate();
              }
            }}
          />
        </div>
      </td>
    </tr>
  );
}