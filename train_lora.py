"""LoRA SFT on Qwen2.5 instruct models, local CUDA bf16 (RTX 3090).
Usage:
  python train_lora.py --model Qwen/Qwen2.5-3B-Instruct --out outputs/lora-3b
  python train_lora.py --model Qwen/Qwen2.5-7B-Instruct --out outputs/lora-7b --batch 1 --grad_accum 16
  python train_lora.py --model Qwen/Qwen2.5-7B-Instruct --out outputs/lora-7b --qlora   # OOM fallback
"""
import argparse, json, time, pathlib, torch
from datasets import load_dataset
from transformers import (AutoTokenizer, AutoModelForCausalLM, TrainingArguments,
                          Trainer, DataCollatorForLanguageModeling)
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="Qwen/Qwen2.5-3B-Instruct")
ap.add_argument("--epochs", type=float, default=2)
ap.add_argument("--lr", type=float, default=1e-4)
ap.add_argument("--batch", type=int, default=2)
ap.add_argument("--grad_accum", type=int, default=8)
ap.add_argument("--out", default="outputs/lora-3b")
ap.add_argument("--max_len", type=int, default=768)
ap.add_argument("--qlora", action="store_true", help="4-bit QLoRA fallback if bf16 OOMs")
a = ap.parse_args()
assert torch.cuda.is_available(), "CUDA GPU required"
print("GPU:", torch.cuda.get_device_name(0),
      "free~", torch.cuda.mem_get_info()[0] // (1024**2), "MiB",
      "| qlora=", a.qlora)

R = pathlib.Path(__file__).parent
tok = AutoTokenizer.from_pretrained(a.model)
tok.pad_token = tok.pad_token or tok.eos_token
dt = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16

if a.qlora:
    from transformers import BitsAndBytesConfig
    bnb = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_compute_dtype=dt,
                             bnb_4bit_use_double_quant=True, bnb_4bit_quant_type="nf4")
    model = AutoModelForCausalLM.from_pretrained(a.model, quantization_config=bnb, device_map="auto")
    model = prepare_model_for_kbit_training(model)
    mode = "qlora4bit"
else:
    model = AutoModelForCausalLM.from_pretrained(a.model, dtype=dt).cuda()
    mode = "bf16_lora"

model.gradient_checkpointing_enable()
if hasattr(model, "enable_input_require_grads"):
    model.enable_input_require_grads()

model = get_peft_model(model, LoraConfig(
    r=16, lora_alpha=32, lora_dropout=0.05,
    target_modules=["q_proj", "k_proj", "v_proj", "o_proj"],
    task_type="CAUSAL_LM"))
model.print_trainable_parameters()

ds = load_dataset("json", data_files={
    "train": str(R / "data/train.jsonl"),
    "eval": str(R / "data/eval.jsonl")})

def tokenize(e):
    text = tok.apply_chat_template(e["messages"], tokenize=False)
    return tok(text, truncation=True, max_length=a.max_len)

ds = ds.map(tokenize, remove_columns=["messages"])
args = TrainingArguments(
    a.out, num_train_epochs=a.epochs,
    per_device_train_batch_size=a.batch,
    per_device_eval_batch_size=max(1, a.batch),
    gradient_accumulation_steps=a.grad_accum,
    learning_rate=a.lr, logging_steps=10,
    eval_strategy="epoch", save_strategy="no",
    bf16=dt == torch.bfloat16 and not a.qlora,
    fp16=dt == torch.float16 and not a.qlora,
    gradient_checkpointing=True,
    report_to=[], warmup_steps=20)
tr = Trainer(model=model, args=args,
             train_dataset=ds["train"], eval_dataset=ds["eval"],
             data_collator=DataCollatorForLanguageModeling(tok, mlm=False))
t0 = time.time()
tr.train()
secs = time.time() - t0
ev = tr.evaluate()
model.save_pretrained(a.out)
tok.save_pretrained(a.out)
(R / a.out / "train_meta.json").write_text(json.dumps({
    "model": a.model, "train_seconds": round(secs, 1),
    "eval_loss": round(ev["eval_loss"], 4),
    "epochs": a.epochs, "lora_r": 16, "mode": mode,
    "dtype": str(dt).replace("torch.", ""),
}, indent=2), encoding="utf-8")
print(f"done in {secs:.1f}s; eval_loss={ev['eval_loss']:.4f}; mode={mode}; saved {a.out}")
