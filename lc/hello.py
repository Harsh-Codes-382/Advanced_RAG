from langchain_anthropic import ChatAnthropic
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser
from raw.config import GEN_MAX_TOKENS, GEN_MODEL

llm = ChatAnthropic(model_name=GEN_MODEL, max_tokens=GEN_MAX_TOKENS)

resp = llm.invoke("Reply with exactly: hello from langchain")
print("A) type :", type(resp).__name__)     # AIMessage
print("A) text :", resp.content)
print("A) usage:", resp.usage_metadata)

chain = llm | StrOutputParser()
out = chain.invoke("Reply with exactly: parsed")
print("B) type :", type(out).__name__)
print("B) text :", out)

prompt = ChatPromptTemplate(
    [
        ("system", "You answer in exactly one short sentence."),
      ("human", "Explain {topic} for someone studying for AWS CLF-C02.")
    ]
)

full = prompt | llm | StrOutputParser()
print("C) text :", full.invoke({"topic": "an Availability Zone"}))

