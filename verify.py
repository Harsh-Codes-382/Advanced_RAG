import os
from dotenv import load_dotenv
from pinecone import Pinecone
from sentence_transformers import SentenceTransformer
import tiktoken
import torch

load_dotenv()

key = os.getenv("PINECONE_API_KEY")
if not key:
    raise SystemExit("PINECONE_API_KEY must be provided")

pc = Pinecone(api_key=key)

# cheapest verification
indexes = pc.list_indexes()

res = SentenceTransformer('all-MiniLM-L6-v2').encode("hello")
print(f"shape: {res.shape}")

tokeni = tiktoken.get_encoding("cl100k_base").encode("Hello world")
print("tokeni: ", tokeni)

print(f"Cuda: {torch.cuda.is_available()}")
print(f"deviceName: {torch.cuda.get_device_name(0)}")

print(f"✅ Connected. Key ends in ...{key[-4:]}")
print(f"Indexes in this project: {[i['name'] for i in indexes] or 'none yet'}")

