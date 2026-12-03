/* generated using openapi-typescript-codegen -- do not edit */
/* istanbul ignore file */
/* tslint:disable */
/* eslint-disable */
/**
 * An explicit decision that two entities are, or are not, the same.
 *
 * No other field is accepted: an explicit decision carries no free text.
 */
export type OutputIdentityPairDecisionRequest = {
    decision: 'merge' | 'keep_apart';
    entity_a: string;
    entity_b: string;
};

