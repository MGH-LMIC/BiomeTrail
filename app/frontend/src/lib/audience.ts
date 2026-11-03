/*
* Build-time audience, never a query parameter or caller-controlled permission flag.
*/
export const IS_PUBLIC = (import.meta as ImportMeta & { env: { MODE: string } }).env.MODE === "public";
