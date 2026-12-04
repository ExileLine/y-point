import { listAgentModels, listSkills, listToolCatalog } from "../api";
import { useResourceQuery } from "../hooks/useResourceQuery";
import { listAllKnowledgeBases } from "../knowledge-api";

export function useStudioDirectories() {
  const models = useResourceQuery(listAgentModels, []);
  const toolDirectory = useResourceQuery(listToolCatalog, { builtin: [], user_tools: [] });
  const skills = useResourceQuery(listSkills, []);
  const knowledge = useResourceQuery(listAllKnowledgeBases, []);
  return { models, toolDirectory, skills, knowledge };
}
