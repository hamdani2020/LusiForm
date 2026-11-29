import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router";

import { ApiError } from "@/api/client";
import type { Me } from "@/api/me";
import { fetchProject, type Project } from "@/api/projects";
import { useAuth } from "@/auth/context";
import { ProjectWorkspace } from "@/components/ProjectWorkspace";
import { StatusCard } from "@/components/StatusCard";
import { Button } from "@/components/ui/button";

interface ProjectGateProps {
  me: Me;
  onSignOut: () => void;
  /** 0 for project-level pages, otherwise the stage number. */
  stage: number;
  children: (project: Project, projectId: string) => ReactNode;
}

/** Loads the project named in the URL and shows `children(project, projectId)` once it is there. */
export function ProjectLoader({
  children,
}: {
  children: (project: Project, projectId: string) => ReactNode;
}) {
  const { projectId = "" } = useParams();
  const { api } = useAuth();
  const project = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => fetchProject(api, projectId),
  });

  if (project.isPending) {
    return <StatusCard busy title="Opening project" body="Loading the project…" />;
  }
  if (project.isError) {
    const notFound = project.error instanceof ApiError && project.error.status === 404;
    return (
      <StatusCard
        title={notFound ? "Project not found" : "We couldn't open this project"}
        body={
          notFound
            ? "It may have been removed, or it belongs to another partner."
            : "Please try again."
        }
      >
        {notFound ? null : <Button onClick={() => void project.refetch()}>Try again</Button>}
        <Button asChild variant="outline">
          <Link to="/">Back to projects</Link>
        </Button>
      </StatusCard>
    );
  }
  return <>{children(project.data, projectId)}</>;
}

/** `ProjectLoader`, then the children inside the project workspace layout. */
export function ProjectGate({ me, onSignOut, stage, children }: ProjectGateProps) {
  return (
    <ProjectLoader>
      {(project, projectId) => (
        <ProjectWorkspace me={me} onSignOut={onSignOut} project={project} stage={stage}>
          {children(project, projectId)}
        </ProjectWorkspace>
      )}
    </ProjectLoader>
  );
}
