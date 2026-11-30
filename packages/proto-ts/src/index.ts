export * as CommonProto from './gen/versus/v1/common';
export * as AgentProto from './gen/versus/v1/agent';
export * as GatewayProto from './gen/versus/v1/gateway';
export { LocalAgentServiceClient, LocalAgentServiceService } from './gen/versus/v1/agent';
export { CloudGatewayServiceClient, CloudGatewayServiceService } from './gen/versus/v1/gateway';
export * as grpc from '@grpc/grpc-js';
