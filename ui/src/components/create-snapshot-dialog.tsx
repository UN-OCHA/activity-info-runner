import {
  Button,
  Dialog,
  DialogBody,
  DialogFooter,
  FormGroup,
  InputGroup,
  MenuItem,
} from "@blueprintjs/core";
import { Select } from "@blueprintjs/select";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { API_BASE, queryClient, toaster } from "../utils";

export default function CreateSnapshotDialog() {
  const [open, setOpen] = useState(false);
  const [databaseId, setDatabaseId] = useState<string | undefined>(undefined);
  const [description, setDescription] = useState<string>("Manual Snapshot");

  const { data: entities } = useQuery({
    queryKey: ["entities"],
    queryFn: async () => {
      const res = await fetch(`${API_BASE}/entities`);
      return (await res.json()) as {
        databases: {
          databaseId: string;
          label: string;
          description: string;
        }[];
      };
    },
  });

  const effectiveDatabaseId = databaseId ?? entities?.databases[0]?.databaseId;

  const { mutate, isPending } = useMutation({
    mutationFn: async () => {
        const response = await fetch(`${API_BASE}/snapshots`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
            },
            body: JSON.stringify({
                database_id: effectiveDatabaseId,
                description: description,
            }),
        });
        if (!response.ok) throw new Error("Failed to create snapshot");
        return response.json();
    },
    onSuccess: () => {
      setOpen(false);
      queryClient.invalidateQueries({
        queryKey: ["snapshots"],
      });
      toaster.show({
        message: "Snapshot creation started",
        intent: "success",
        icon: "camera",
      });
    },
    onError: () => {
      toaster.show({
        message: "Failed to start snapshot creation",
        intent: "danger",
        icon: "error",
      });
    },
  });

  const activeDatabase = entities?.databases.find(
    (d) => d.databaseId === effectiveDatabaseId,
  );

  return (
    <>
      <Button
        icon="camera"
        text="Create snapshot"
        intent="primary"
        onClick={() => setOpen(true)}
      />
      <Dialog
        isOpen={open}
        onClose={() => setOpen(false)}
        title="Create database snapshot"
        icon="camera"
        lazy
      >
        <DialogBody>
          <FormGroup
            label="Database"
            helperText="The ActivityInfo database to snapshot"
          >
            <Select
              activeItem={activeDatabase}
              items={entities?.databases ?? []}
              itemRenderer={(item, { handleClick, handleFocus, modifiers }) => {
                if (!modifiers.matchesPredicate) {
                  return null;
                }
                return (
                  <MenuItem
                    active={modifiers.active}
                    disabled={modifiers.disabled}
                    key={item.databaseId}
                    text={item.label}
                    onClick={handleClick}
                    onFocus={handleFocus}
                    roleStructure="listoption"
                    label={item.description}
                  />
                );
              }}
              onItemSelect={(item) => {
                setDatabaseId(item.databaseId);
              }}
              itemPredicate={(query, database, _index, exactMatch) => {
                  const normalizedLabel = database.label.toLowerCase();
                  const normalizedQuery = query.toLowerCase();
                  if (exactMatch) {
                      return normalizedLabel === normalizedQuery;
                  } else {
                      return normalizedLabel.includes(normalizedQuery)
                  }
              }}
            >
              <Button
                text={
                  activeDatabase ? activeDatabase.label : "Select a database"
                }
                endIcon="double-caret-vertical"
                alignText="start"
                fill
              />
            </Select>
          </FormGroup>
          <FormGroup
            label="Description"
            helperText="Optional description for this snapshot"
          >
            <InputGroup
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="e.g. Before bulk update"
            />
          </FormGroup>
        </DialogBody>
        <DialogFooter
          actions={[
            <Button key="cancel" text="Cancel" onClick={() => setOpen(false)} />,
            <Button key="submit"
              icon="camera"
              text="Create"
              intent="primary"
              onClick={() => mutate()}
              loading={isPending}
              disabled={effectiveDatabaseId === undefined}
            />,
          ]}
        />
      </Dialog>
    </>
  );
}
