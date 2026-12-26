/** Every route sbhub.py serves, with the body it takes and each answer by status. */
import { z } from "zod";
import * as s from "./schemas.ts";

type Answers = Readonly<Partial<Record<number, z.ZodType>>>;

interface RouteSpec {
  readonly body?: z.ZodType;
  /** json: a JSON answer; text: text/plain on 200; media: a picture or clip (an empty text/plain 404). */
  readonly kind: "json" | "text" | "media";
  readonly answers: Answers;
}

const json = <A extends Answers>(answers: A) => ({ kind: "json" as const, answers });
const text = <A extends Answers>(answers: A) => ({ kind: "text" as const, answers });
const post = <B extends z.ZodType, A extends Answers>(body: B, answers: A) => ({ kind: "json" as const, body, answers });

const OTHER_ROUTES = {
  "GET /api/state": json({ 200: s.State }),
  "GET /api/phone": json({ 200: s.PhoneAnswer }),
  "GET /api/agents/models": json({ 200: s.AgentsModelsAnswer }),
  "GET /api/devices": json({ 200: s.DevicesAnswer }),
  "GET /api/trail": json({ 200: s.Trail, 404: s.ApiError }),
  "GET /api/nights": json({ 200: s.NightsAnswer }),
  "GET /api/night": json({ 200: s.NightDetail, 404: s.ApiError }),
  "GET /api/night-summary": json({ 200: s.NightSummary, 404: s.ApiError }),
  "GET /api/runs": json({ 200: s.RunsPage }),
  "GET /api/history": json({ 200: s.HistoryPage, 400: s.ApiError }),
  "GET /api/run": json({ 200: s.RunDetail, 404: s.ApiError }),
  "GET /api/tickets": json({ 200: s.Tickets }),
  "GET /api/map": json({ 200: s.MapRoute, 404: s.ApiError }),
  "GET /api/route": json({ 200: s.GoalRoute, 404: s.ApiError }),
  "GET /api/ticket": json({ 200: s.TicketDetail, 404: s.ApiError }),
  "GET /api/item/report": text({ 200: s.ItemText, 404: s.ApiError }),
  "GET /api/item/log": text({ 200: s.ItemText, 404: s.ApiError }),
  "GET /api/item/feed": json({ 200: s.ItemFeed, 404: s.ApiError }),
  "GET /api/media": { kind: "media" as const, answers: { 200: s.MediaType, 206: s.MediaType, 404: z.literal(""), 416: z.literal("") } },
  "GET /api/question/:id": json({ 200: s.Question, 404: s.ApiError }),
  "GET /api/quick/:id": json({ 200: s.Quick, 404: s.ApiError }),
  "GET /api/event": json({ 200: s.EventAnswer, 404: s.ApiError }),

  "POST /api/answer/defaults": post(s.AnswerDefaultsBody, { 200: s.AnswerDefaultsOut }),
  "POST /api/report": post(s.ReportBody, { 200: s.ReportAnswer }),
  "POST /api/lock": post(s.LockBody, { 200: s.Ok, 409: s.LockHeld }),
  "POST /api/unlock": post(s.LockBody, { 200: s.Ok }),
  "POST /api/ask": post(s.AskBody, { 200: s.IdAnswer }),
  "POST /api/quick": post(s.QuickBody, { 200: s.QuickAsked }),
  "POST /api/answer": post(s.AnswerBody, { 200: s.Ok, 404: s.ApiError }),
  "POST /api/send": post(s.SendBody, { 200: s.IdAnswer }),
  "POST /api/unsend": post(s.UnsendBody, { 200: s.Ok, 404: s.ApiError }),
  "POST /api/take": post(s.TakeBody, { 200: s.TakeAnswer }),
  "POST /api/events": post(s.EventBody, { 200: s.EventAnswer }),
  "POST /api/night/start": post(s.NightStartBody, { 200: s.NightAnswer }),
  "POST /api/night/stop": post(s.NightStopBody, { 200: s.NightAnswer }),
  "POST /api/night/rename": post(s.NightRenameBody, { 200: s.NightAnswer }),
  "POST /api/night/fresh": post(s.NightFreshBody, { 200: s.NightFreshAnswer }),
  "POST /api/run/join": post(s.RunJoinBody, { 200: s.RunJoinAnswer }),
  "POST /api/run/leave": post(s.RunLeaveBody, { 200: s.Ok }),
  "POST /api/run/integrate": post(s.RunIntegrateBody, { 200: s.QueueAnswer }),
  "POST /api/run/take": post(s.RunTakeBody, { 200: s.RunTakeAnswer }),
  "POST /api/run/done": post(s.RunDoneBody, { 200: s.QueueAnswer }),
  "POST /api/run/seen": post(s.RunSeenBody, { 200: s.Ok }),
  "POST /api/agents/dismiss": post(s.AgentsDismissBody, { 200: s.Ok }),
  "POST /api/agents/clear-quiet": post(s.EmptyBody, { 200: s.ClearQuietAnswer }),
  "POST /api/agents/scan": post(s.EmptyBody, { 200: s.ScanAnswer }),
  "POST /api/agents/model": post(s.AgentsModelBody, { 200: s.ScanAnswer }),
  "POST /api/devices/add": post(s.DeviceAddBody, { 200: s.DevicesAnswer }),
  "POST /api/devices/remove": post(s.DeviceNameBody, { 200: s.DevicesAnswer }),
  "POST /api/devices/check": post(s.DeviceNameBody, { 200: s.DevicesAnswer }),
  "POST /api/devices/switch": post(s.DeviceSwitchBody, { 200: s.DevicesAnswer }),
  "POST /api/devices/home": post(s.DeviceHomeBody, { 200: s.DevicesAnswer }),
  "POST /api/review/now": post(s.ReviewNowBody, { 200: s.ReviewNowAnswer }),
  "POST /api/restart": post(s.RestartBody, { 200: s.RestartAnswer, 409: s.RestartLanding }),
  "POST /api/ticket/:action": post(s.TicketActionBody, { 200: s.TicketActionOut }),
} as const satisfies Record<string, RouteSpec>;

const QUEUE_ROUTES = {
  "POST /api/queue/set": post(s.QueueSetBody, { 200: s.QueueSetAnswer, 409: s.QueueStale }),
  "POST /api/queue/move": post(s.QueueMoveBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
  "POST /api/queue/map": post(s.QueueMapBody, { 200: s.QueueMapAnswer, 409: s.QueueStale }),
  "POST /api/queue/move_map": post(s.QueueMoveMapBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
  "POST /api/queue/pause": post(s.QueuePauseBody, { 200: s.QueueAnswer }),
  "POST /api/queue/parallel": post(s.QueueParallelBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
  "POST /api/queue/shares": post(s.QueueSharesBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
  "POST /api/queue/agent": post(s.QueueAgentBody, { 200: s.QueueAnswer }),
  "POST /api/queue/agents": post(s.QueueAgentsBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
  "POST /api/queue/agent_max": post(s.QueueAgentMaxBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
  "POST /api/queue/agent_hide": post(s.QueueAgentHideBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
  "POST /api/queue/options": post(s.QueueOptionsBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
} as const satisfies Record<string, RouteSpec>;

const QUEUE_JOB_ROUTES = {
  "POST /api/queue/job": post(s.QueueJobBody, { 200: s.QueueJobAnswer }),
  "POST /api/queue/integrate": post(s.QueueIntegrateBody, { 200: s.QueueIntegrateAnswer }),
  "POST /api/queue/land": post(s.QueueLandBody, { 200: s.QueueLandAnswer }),
  "POST /api/queue/finish": post(s.QueueFinishBody, { 200: s.QueueFinishAnswer }),
  "POST /api/queue/remove_job": post(s.QueueRemoveJobBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
  "POST /api/queue/stop": post(s.QueueStopBody, { 200: s.QueueAnswer, 409: s.QueueStale }),
  "POST /api/queue/add": post(s.QueueAddBody, { 200: s.QueueAddAnswer }),
  "POST /api/queue/route": post(s.QueueRouteBody, { 200: s.QueueRouteAnswer }),
  "POST /api/queue/remove": post(s.QueueRemoveBody, { 200: s.QueueRemoveAnswer }),
  "POST /api/queue/item_agent": post(s.QueueItemAgentBody, { 200: s.QueueAnswer }),
} as const satisfies Record<string, RouteSpec>;

/** Lists joined by name: written out as one, the type is longer than TypeScript will put in a declaration (TS7056). */
export const ROUTES: typeof OTHER_ROUTES & typeof QUEUE_ROUTES & typeof QUEUE_JOB_ROUTES = { ...OTHER_ROUTES, ...QUEUE_ROUTES, ...QUEUE_JOB_ROUTES };

export type RouteName = keyof typeof ROUTES;

type Spec<K extends RouteName> = (typeof ROUTES)[K];
/** The body a POST route takes. */
export type RouteBody<K extends RouteName> = Spec<K> extends { body: infer B extends z.ZodType } ? z.infer<B> : never;
/** What a route answers with a given status. */
export type RouteAnswer<K extends RouteName, S extends number = 200> =
  Spec<K>["answers"] extends Record<S, infer A extends z.ZodType> ? z.infer<A> : never;

/** Any 400, 403, 404 or 500 a route does not list answers with ApiError. */
const ERRORS = new Set([400, 403, 404, 500]);

/** The route a request goes to: "GET /api/question/ab12" is "GET /api/question/:id". */
export function routeOf(method: string, path: string): RouteName | undefined {
  const bare = path.split("?", 1)[0] ?? "";
  const exact = `${method} ${bare}`;
  if (exact in ROUTES) return exact as RouteName;
  if (method === "GET" && /^\/api\/question\/[^/]+$/.test(bare)) return "GET /api/question/:id";
  if (method === "GET" && /^\/api\/quick\/[^/]+$/.test(bare)) return "GET /api/quick/:id";
  const action = /^\/api\/ticket\/([^/]+)$/.exec(bare)?.[1];
  if (method === "POST" && action !== undefined && s.TicketAction.safeParse(action).success) return "POST /api/ticket/:action";
  return undefined;
}

/** The schema a route's answer with this status must parse with, or undefined for a status it never gives. */
export function answerSchema(route: RouteName, status: number): z.ZodType | undefined {
  const answers: Answers = ROUTES[route].answers;
  return answers[status] ?? (ERRORS.has(status) && ROUTES[route].kind !== "media" ? s.ApiError : undefined);
}

/** The schema of a POST route's body. */
export function bodySchema(route: RouteName): z.ZodType | undefined {
  const spec: RouteSpec = ROUTES[route];
  return spec.body;
}
