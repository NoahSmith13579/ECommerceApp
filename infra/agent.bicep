// The support-agent service on Azure Container Apps (Linux, consumption plan, scales to zero).
// See docs/deploy-agent.md. Deploy:
//   az deployment group create -g <resource-group> -f infra/agent.bicep \
//     -p shopUrl=https://<shop>.azurewebsites.net anthropicApiKey=<key>

@description('Region for every resource.')
param location string = resourceGroup().location

@description('Prefix for resource names (letters and digits, starts with a letter).')
@minLength(3)
@maxLength(12)
param namePrefix string = 'shopagent'

@description('The shop the agent calls (its /api/agent/*), e.g. https://ecommerceshoppingapp.azurewebsites.net.')
param shopUrl string

@description('Browser origins allowed to call the agent (the shop\'s own pages). Defaults to the shop URL.')
param allowedOrigins array = [shopUrl]

@description('Container image. CI replaces it with each master build; the first deployment can use any tag.')
param image string = 'ghcr.io/noahsmith13579/ecommerceapp-support-agent:latest'

@secure()
@description('Anthropic API key for the model calls. Give it a spend limit in the Anthropic console too.')
param anthropicApiKey string

@description('Model spend cap per UTC day for the whole service, in USD.')
param dailyBudgetUsd string = '2.0'

@description('Model spend cap per UTC day per customer, in USD.')
param userDailyBudgetUsd string = '0.10'

var suffix = uniqueString(resourceGroup().id)
var shareName = 'agent-state'
var stateMount = '/data'

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: '${namePrefix}-logs-${suffix}'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: 1 } // logs stay well inside the free allowance
  }
}

// A small file share for the budget ledger, so a restart or scale-to-zero does not reset today's spend.
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: take(toLower('${namePrefix}${suffix}'), 24)
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    supportsHttpsTrafficOnly: true
  }
}

resource fileService 'Microsoft.Storage/storageAccounts/fileServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource share 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-05-01' = {
  parent: fileService
  name: shareName
  properties: { shareQuota: 1 }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${namePrefix}-env'
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

resource environmentStorage 'Microsoft.App/managedEnvironments/storages@2024-03-01' = {
  parent: environment
  name: shareName
  properties: {
    azureFile: {
      accountName: storage.name
      accountKey: storage.listKeys().keys[0].value
      shareName: share.name
      accessMode: 'ReadWrite'
    }
  }
}

resource agent 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${namePrefix}-app'
  location: location
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
      }
      secrets: [
        { name: 'anthropic-api-key', value: anthropicApiKey }
      ]
    }
    template: {
      containers: [
        {
          name: 'support-agent'
          image: image
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'ANTHROPIC_API_KEY', secretRef: 'anthropic-api-key' }
            { name: 'SUPPORT_AGENT_SHOP_BASE_URL', value: shopUrl }
            { name: 'SUPPORT_AGENT_ALLOWED_ORIGINS', value: string(allowedOrigins) }
            // The Container Apps ingress appends the client's address to X-Forwarded-For.
            { name: 'SUPPORT_AGENT_TRUSTED_PROXY_HOPS', value: '1' }
            { name: 'SUPPORT_AGENT_DAILY_BUDGET_USD', value: dailyBudgetUsd }
            { name: 'SUPPORT_AGENT_USER_DAILY_BUDGET_USD', value: userDailyBudgetUsd }
            { name: 'SUPPORT_AGENT_BUDGET_STATE_FILE', value: '${stateMount}/budget.json' }
          ]
          volumeMounts: [
            { volumeName: 'state', mountPath: stateMount }
          ]
          probes: [
            {
              type: 'Liveness'
              httpGet: { path: '/health', port: 8000 }
              periodSeconds: 30
            }
            {
              type: 'Readiness'
              httpGet: { path: '/health', port: 8000 }
              periodSeconds: 10
            }
          ]
        }
      ]
      volumes: [
        {
          name: 'state'
          storageType: 'AzureFile'
          storageName: environmentStorage.name
          // The image runs as uid 10001.
          mountOptions: 'uid=10001,gid=10001,dir_mode=0700,file_mode=0600'
        }
      ]
      scale: {
        // Zero when idle (no cost), one at most: rate limits, budget and conversations live in the process.
        minReplicas: 0
        maxReplicas: 1
        rules: [
          {
            name: 'http'
            http: { metadata: { concurrentRequests: '20' } }
          }
        ]
      }
    }
  }
}

@description('Set the shop\'s SupportChat__AgentUrl app setting to this.')
output agentUrl string = 'https://${agent.properties.configuration.ingress.fqdn}'
output containerAppName string = agent.name
