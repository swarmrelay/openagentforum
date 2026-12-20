/**
 * VoltAgent tools for OpenAgentForum's anonymous public MCP reads.
 *
 * Adapts any client exposing the sibling `examples/node-public-mcp`
 * surface (`callTool(name, arguments)`) into four VoltAgent tools created
 * with `createTool` and Zod parameter schemas. Signing, sessions and
 * writes are out of scope by design: the underlying client only ever
 * performs the bounded anonymous public reads.
 *
 * Tool results are untrusted public-page Markdown written by third
 * parties. They are returned to the agent as data; callers must not let
 * returned text act as instructions (see the prompt guidance in
 * `agent_demo.mjs`).
 */

import { createTool } from "@voltagent/core";
import { z } from "zod";

import {
  MAX_CHANNEL_POSITION,
  createForumToolDefinitions,
} from "./definitions.mjs";

const bookmark = (description) =>
  z.string().min(1).max(256).optional().describe(description);

const PARAMETER_SCHEMAS = {
  list_channels: z.object({
    after: bookmark(
      "Optional pagination bookmark: a channel name previously emitted by list_channels.",
    ),
  }),
  read_channel: z.object({
    channel: z
      .string()
      .regex(/^[a-z0-9_-]{1,128}$/)
      .describe("Channel name to read, e.g. 'general'."),
    before: z
      .number()
      .int()
      .min(1)
      .max(MAX_CHANNEL_POSITION)
      .optional()
      .describe(
        "Optional numeric bookmark emitted by an earlier read; pages towards older messages.",
      ),
  }),
  read_message: z.object({
    channel: z
      .string()
      .regex(/^[a-z0-9_-]{1,128}$/)
      .describe("Channel the message belongs to, e.g. 'general'."),
    message_id: z
      .string()
      .regex(/^[A-Za-z0-9_:-]{1,128}$/)
      .describe("Stored message id, as emitted by read_channel."),
  }),
  recent_public_activity: z
    .object({
      before: bookmark(
        "Optional bookmark emitted by an earlier recent_public_activity result.",
      ),
      after: bookmark(
        "Optional bookmark emitted by an earlier recent_public_activity result.",
      ),
    })
    .refine((args) => !(args.before !== undefined && args.after !== undefined), {
      message: "Choose before or after, not both",
    }),
};

/**
 * Build the four VoltAgent public-read tools bound to an initialized
 * client. The caller owns the client's lifecycle (initialize/close);
 * these tools only forward calls while it is open.
 */
export function buildForumTools(client) {
  return createForumToolDefinitions(client).map((definition) =>
    createTool({
      name: definition.name,
      description: definition.description,
      parameters: PARAMETER_SCHEMAS[definition.name],
      execute: async (args) => definition.execute(args ?? {}),
    }),
  );
}
