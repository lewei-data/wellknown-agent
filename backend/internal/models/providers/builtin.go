package providers

import "github.com/sefs/metahub/internal/models/internal/configcopy"

// Builtins returns independent provider definitions without registering global state.
func Builtins() []*Definition {
	return configcopy.Clone([]*Definition{
		newAliyunProvider(),
		newAnthropicProvider(),
		newAzureOpenaiProvider(),
		newCohereProvider(),
		newDeepseekProvider(),
		newGeminiProvider(),
		newGenericProvider(),
		newGpustackProvider(),
		newHuggingFaceTEIProvider(),
		newHunyuanProvider(),
		newJinaProvider(),
		newLitellmProvider(),
		newLkeapProvider(),
		newLongcatProvider(),
		newMimoProvider(),
		newMinimaxProvider(),
		newModelscopeProvider(),
		newMoonshotProvider(),
		newNovitaProvider(),
		newNvidiaProvider(),
		newOpenaiProvider(),
		newOpencodeProvider(),
		newOpenDesignProvider(),
		newOpenrouterProvider(),
		newPineconeProvider(),
		newQianfanProvider(),
		newQiniuProvider(),
		newRequestyProvider(),
		newRuncrateProvider(),
		newSiliconflowProvider(),
		newVolcengineProvider(),
		newWeKnoraCloudProvider(),
		newZhipuProvider(),
	})
}
