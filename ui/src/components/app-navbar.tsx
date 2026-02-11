import {
  Alignment,
  Button,
  Icon,
  Navbar,
  NavbarDivider,
  NavbarGroup,
  NavbarHeading,
} from "@blueprintjs/core";
import { useLocation, useNavigate } from "slim-react-router";
import RunScriptDialog from "./run-script-dialog";
import UserMenu from "./user-menu";
import WorkerStatusIndicator from "./worker-status";
import type {ReactNode} from "react";

interface AppNavbarProps {
  action?: ReactNode;
}

export default function AppNavbar({ action }: AppNavbarProps) {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  return (
    <Navbar>
      <NavbarGroup align={Alignment.START}>
        <NavbarHeading className="flex flex-row items-center gap-2">
          <Icon icon="playbook" />
          <p className="mb-0!">
            <span className="font-black">ActivityInfo</span> Runner
          </p>
        </NavbarHeading>
        <NavbarDivider />
        <div className="flex flex-row gap-2">
          <Button
            variant="minimal"
            icon="home"
            text="Workflow runs"
            active={pathname == "/"}
            onClick={() => navigate("/")}
          />
          <Button
            variant="minimal"
            icon="camera"
            text="Database snapshots"
            active={pathname == "/snapshots"}
            onClick={() => navigate("/snapshots")}
          />
        </div>
      </NavbarGroup>
      <NavbarGroup align={Alignment.END}>
        <WorkerStatusIndicator />
        <NavbarDivider />
        {action ?? <RunScriptDialog />}
        <NavbarDivider />
        <UserMenu />
      </NavbarGroup>
    </Navbar>
  );
}
