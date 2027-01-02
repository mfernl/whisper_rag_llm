# What Gemini replies when it judges an answer

Spec 008 T6, run by hand on 2027-01-02. Judge: `gemini-3.5-flash-lite` (free tier), with the metrics of RAGAS 0.4.4. Cost: 0 USD.

The judge never gives the score itself. It answers small questions in JSON, and RAGAS turns those replies into a number from 0 to 1 with simple arithmetic. This file has the complete replies for one real answer, and then the replies to the invented texts of T5.

## The answer that was judged

| | |
|---|---|
| Question (q04) | ¿De qué se alimentan mayormente los guacamayos de barba azul? |
| Answer of `/ask` | Los guacamayos de barba azul se alimentan de otras especies de palmas, que forman una parte importante de su dieta. |
| Expected answer | Se alimentan sobretodo de nueces de palma. |

**Why this one.** It looks right and it isn't: the recording says that these macaws eat mostly palm **nuts**, and the answer only says "other species of palms". In spec 006 a person marked the same mistake as wrong. So here we can see if the judge notices it, and which metric shows where the mistake comes from. The answer is the one that `/ask` gave on 2026-12-31 (`2026-12-31-agent-2.json`).

**What `/ask` read before it answered**, best first:

1. **Fragment 1** (recording r1, 04:07 to 04:57): importante de su dieta, se alimenta de otras especies de palmas. Todas estas especies poseen una amplia distribución en el tropico y subtropico del centro de Sudamérica. La temporada reproductiva comienza en troc tubre y noviembre en coincidencia con el inicio de la temporada lluviosa, podiendo extender a Stabrill. Con la avance de los estudios sobre su biología, los investigadores se inclinan por considerar que el guacamayo barba azul no es una vez especializada en una habitad o especie vegetal en particular utilizando en cambio los recursos disponibles en el área en que se habita. Esto también se corresponde con la elección de la especie arboria por tabura de sonido. Este lo construyen huecos de árboles de por lo menos

2. **Fragment 2** (recording r1, 00:40 to 01:30): del real sitio de captura o confusiones con la muy similar Ara Ara una. Hoy extinguida en todo su distribución austral. Debido las similitudes morphológicas entre ambas y a la confusa de historia taxónómica que relacionó a estos taxones. Se encuentran peligros crítico de extinción y su población el libertad ronda solo los 450 hasta 500 y individuos. La demanda de estos guacamayos como aves de compañía ha hermado hasta el límite de sus poblaciones, por lo que leyes nacionales e internacionales por IBSU captura y comercio. Son numerosos dos nombres con que esta vez conocida en castellano. Huacamayo barba azul, Huacamayo barba azul, Huacamayo barba azul, Huacamayo garganta azul,

3. **Fragment 3** (recording r2, 01:24 to 02:12): También tiene una franja brillante al reddaro de sus suscuros ojos. Al contrario que otras especies de guacamayos, carece de una máscara, sin plumas alrededor de la zona de los ojos. Machos y embras son casi indistinguibles, aunque por lo general, las sembras son un poco más esvelta. El guacamayo jacinto se alimenta de una gran cantidad de frutos maduros, como el mango, no es semillas, mayas, flores, brotes y hojas. Cada día realizan vuelos por la mañana y por la tarde, para ir en busca de arcillas. Muy rican minerales, la cual ingiere para neutralizar las toxinas que contienen los frutos sin madurar de los que a menudo salimenta. Estas aves anidas de nagujeros y huecos de los árboles.

4. **Fragment 4** (recording r1, 01:23 to 02:13): Huacamayo barba azul, Huacamayo barba azul, Huacamayo barba azul, Huacamayo garganta azul, Ara a sullia marillo, Caninde, Huacamayo caninde, Huacamayo garganta celeste, Huacamayo amarillo, etcétera. El nombre volviano para la especie es Paraba Barba azul, siendo Paraba el término con el que en ese país desirnan a los horrendes Huacamayos. Pose un tamaño, en el 95 cm, llegando hasta 98 y un peso que ronda los 800 gramos. Sus palda este color azul al igual que el logo. La cola es a fulceleste y el bien de amarillo. Gracias diferencias con Ara a Ara a una especie muy similar, se encuentran en

5. **Fragment 5** (recording r1, 00:00 to 00:47): Ara, glauco, ularis, o también conocido como el guacamayo, Arva azul, es una especie de obesitas y forme de la familia de los lores muy similar a lo guacamayo azul y amarillo. Ara, Ara, una. Es endémica de los llanos de moxos, en el departamento del vení, al norte de Bolivia, país donde es llamada Paraba, Barva azul. Los numerosos reportes del pasado para otras regiones, el sur de Bolivia, Paraguay y el norte de Argentina, hoy son generalmente cuestionados. Entendiendo los como resultado de aveses capadas del cautiverio, errores en el etiquetado del real sitio de captura o confusiones con la muy similar Ara Ara una. Hoy extinguida en

The saved files have only the fragments that an answer cites, here the first one. The five were found again with the same search, run on this computer: for the questions of that file, all 21 saved citations are in the same place with the same text. Fragment 1 starts in the middle of the sentence, just after the nuts: that is the real cause of the mistake. The spelling mistakes are Whisper's.

## The five scores

| Metric | Score | What it asks |
|---|---|---|
| Faithfulness | 1.00 | Does the answer say only what the LLM read? |
| Answer accuracy | 0.75 | Is the answer right, against the expected one? |
| Answer relevancy | 0.99 | Does the answer talk about the question? |
| Context recall | 1.00 | Did the search find all that the expected answer needs? |
| Context precision | 1.00 | Are the useful fragments at the top? |

**How to read them together.** `/ask` invented nothing (faithfulness) and talked about the question (relevancy). The answer is right only in part (accuracy). A person would blame the search, which didn't find the piece with the nuts. But context recall and context precision say that the search was perfect, and that is not true.

**What this says about the judge.** In spec 006 a person marked the same mistake as wrong, and 0.75 counts as "right" in our evaluation. So for this answer the judge is too kind. One answer proves nothing about the others: T8 compares the judge with 49 verdicts of a person before we use its numbers. That check covers answer accuracy and faithfulness, but not the two search metrics.

## 1. Faithfulness: 1.00

**What it asks.** Does the answer say only things that are in the fragments? First Gemini cuts the answer into simple statements. Then it looks for each one in the fragments: 1 if they say it, 0 if they don't.

### Call 1 of 2

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "question": "¿De qué se alimentan mayormente los guacamayos de barba azul?",
  "answer": "Los guacamayos de barba azul se alimentan de otras especies de palmas, que forman una parte importante de su dieta."
}
```

**Gemini replied:**

```json
{
  "statements": [
    "Los guacamayos de barba azul se alimentan de otras especies de palmas.",
    "Las especies de palmas forman una parte importante de la dieta de los guacamayos de barba azul."
  ]
}
```

Tokens: 396 in, 56 out. Time: 5.9 s.

### Call 2 of 2

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "context": "(fragments 1 to 5, whole, one after the other)",
  "statements": [
    "Los guacamayos de barba azul se alimentan de otras especies de palmas.",
    "Las especies de palmas forman una parte importante de la dieta de los guacamayos de barba azul."
  ]
}
```

**Gemini replied:**

```json
{
  "statements": [
    {
      "statement": "Los guacamayos de barba azul se alimentan de otras especies de palmas.",
      "reason": "El contexto menciona que importante de su dieta, se alimenta de otras especies de palmas, refiriéndose al guacamayo barba azul.",
      "verdict": 1
    },
    {
      "statement": "Las especies de palmas forman una parte importante de la dieta de los guacamayos de barba azul.",
      "reason": "El texto indica que es una parte importante de su dieta y se alimenta de otras especies de palmas.",
      "verdict": 1
    }
  ]
}
```

Tokens: 1551 in, 151 out. Time: 1.1 s.

*1 more call of this metric got a 503 error and no reply.*

**How this becomes the score.** Two statements, and both are in the fragments: 2 of 2 is 1.0. That is correct: `/ask` invented nothing. It repeated half a sentence, because the other half was not in what it read. **Faithful doesn't mean right.**

## 2. Answer accuracy: 0.75

**What it asks.** Does the answer say the same as the expected one? Gemini gives 4 (the same), 2 (in part) or 0 (wrong), and no reason. It is asked twice, and the second time the two answers change places, so the order matters less.

### Call 1 of 2

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "query": "¿De qué se alimentan mayormente los guacamayos de barba azul?",
  "user_answer": "Los guacamayos de barba azul se alimentan de otras especies de palmas, que forman una parte importante de su dieta.",
  "reference_answer": "Se alimentan sobretodo de nueces de palma."
}
```

**Gemini replied:**

```json
{"rating": 2}
```

Tokens: 605 in, 6 out. Time: 1.7 s.

### Call 2 of 2

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "query": "¿De qué se alimentan mayormente los guacamayos de barba azul?",
  "user_answer": "Se alimentan sobretodo de nueces de palma.",
  "reference_answer": "Los guacamayos de barba azul se alimentan de otras especies de palmas, que forman una parte importante de su dieta."
}
```

**Gemini replied:**

```json
{"rating": 4}
```

Tokens: 635 in, 6 out. Time: 0.4 s.

**How this becomes the score.** Each rating is divided by 4: 2 is 0.5 and 4 is 1. The score is the mean of the two, 0.75.

## 3. Answer relevancy: 0.99

**What it asks.** Does the answer talk about what was asked? Gemini sees only the answer, and has to guess the question. It also says if the answer is evasive (`noncommittal`), like "I don't know".

### Call 1 of 1

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "response": "Los guacamayos de barba azul se alimentan de otras especies de palmas, que forman una parte importante de su dieta."
}
```

**Gemini replied:**

```json
{
  "question": "¿De qué se alimentan los guacamayos de barba azul?",
  "noncommittal": 0
}
```

Tokens: 484 in, 31 out. Time: 1.1 s.

**How this becomes the score.** Gemini gives no number here. The app's own embedding model turns the real question and the guessed one into two vectors, and the score is how close they are (the cosine). They are almost the same question, so it is almost 1. An evasive answer would get 0. This metric doesn't look at whether the answer is right.

## 4. Context recall: 1.00

**What it asks.** Did the search find what the right answer needs? Gemini cuts the **expected** answer into statements, and looks for each one in the fragments: 1 if it is there, 0 if it isn't. The answer of `/ask` is not used.

### Call 1 of 1

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "question": "¿De qué se alimentan mayormente los guacamayos de barba azul?",
  "context": "(fragments 1 to 5, whole, one after the other)",
  "answer": "Se alimentan sobretodo de nueces de palma."
}
```

**Gemini replied:**

```json
{
  "classifications": [
    {
      "statement": "Se alimentan sobretodo de nueces de palma.",
      "reason": "El contexto menciona que se alimenta de otras especies de palmas y frutos, aunque no especifica exactamente nueces de palma como alimento principal en una frase directa para esa especie de forma aislada, sin embargo, menciona palmas como parte importante de su dieta.",
      "attributed": 1
    }
  ]
}
```

Tokens: 2148 in, 102 out. Time: 5.1 s.

*1 more call of this metric got a 503 error and no reply.*

**How this becomes the score.** The expected answer has one statement, and Gemini says that it is there: 1 of 1 is 1.0. **This is a mistake of the judge.** No fragment says what they eat most, or mentions their nuts. Its own reason says so ("no especifica exactamente nueces de palma"), but then it gives a 1.

## 5. Context precision: 1.00

**What it asks.** Are the useful fragments at the top of the list? Gemini sees the fragments one by one, next to the question and the **expected** answer, and says if each one was useful: 1 or 0.

### Call 1 of 5

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "question": "¿De qué se alimentan mayormente los guacamayos de barba azul?",
  "context": "(fragment 1, whole)",
  "answer": "Se alimentan sobretodo de nueces de palma."
}
```

**Gemini replied:**

```json
{
  "reason": "The context mentions that palmas (palms) are an important part of their diet and that they use available resources in their habitat rather than being specialized in a single plant species, which supports the answer that they feed mostly on palm nuts.",
  "verdict": 1
}
```

Tokens: 1120 in, 65 out. Time: 1.4 s.

### Call 2 of 5

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "question": "¿De qué se alimentan mayormente los guacamayos de barba azul?",
  "context": "(fragment 2, whole)",
  "answer": "Se alimentan sobretodo de nueces de palma."
}
```

**Gemini replied:**

```json
{
  "reason": "The provided context discusses the conservation status, taxonomy, threats, and alternative names of the blue-throated macaw, but it does not contain any information about what they feed on. Therefore, the context was not useful in arriving at the answer.",
  "verdict": 0
}
```

Tokens: 1119 in, 66 out. Time: 0.9 s.

### Call 3 of 5

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "question": "¿De qué se alimentan mayormente los guacamayos de barba azul?",
  "context": "(fragment 3, whole)",
  "answer": "Se alimentan sobretodo de nueces de palma."
}
```

**Gemini replied:**

```json
{
  "reason": "The context discusses the hyacinth macaw and mentions it feeds on fruits, seeds, and flowers, but does not mention the blue-throated macaw feeding mostly on palm nuts as stated in the answer.",
  "verdict": 0
}
```

Tokens: 1137 in, 57 out. Time: 5.0 s.

### Call 4 of 5

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "question": "¿De qué se alimentan mayormente los guacamayos de barba azul?",
  "context": "(fragment 4, whole)",
  "answer": "Se alimentan sobretodo de nueces de palma."
}
```

**Gemini replied:**

```json
{
  "reason": "The provided context discusses the names, size, weight, and physical coloration of the blue-throated macaw, but it contains no information regarding their diet or what they feed on.",
  "verdict": 0
}
```

Tokens: 1127 in, 53 out. Time: 4.6 s.

### Call 5 of 5

**Sent** (after RAGAS's instructions and examples, which are in English):

```json
{
  "question": "¿De qué se alimentan mayormente los guacamayos de barba azul?",
  "context": "(fragment 5, whole)",
  "answer": "Se alimentan sobretodo de nueces de palma."
}
```

**Gemini replied:**

```json
{
  "reason": "The provided context discusses the geographical distribution, scientific name, and characteristics of the blue-bearded macaw (Ara glaucogularis), but it does not contain any information about its diet or what they feed on.",
  "verdict": 0
}
```

Tokens: 1128 in, 60 out. Time: 3.8 s.

*1 more call of this metric got a 503 error and no reply.*

**How this becomes the score.** Gemini says that only fragment 1 was useful, and it is at the top, so the score is 1.0. Each useful fragment gives the share of useful ones up to its place: here 1 of 1. If the useful one had been second, the score would be 0.5. RAGAS adds a tiny number to avoid dividing by zero, so the saved value is 0.9999999999. Here too the judge is kind: fragment 1 talks about palms, but not about nuts.

## The calls that failed

These scores needed 14 calls. 11 gave a reply, and 3 got the error 503: Google's servers were too busy. Each 503 left its metric without a score, as it should, and that metric was finished later with the replies that it already had. Two more calls are not in this file: one used an invented key, to see how Google refuses it (error 400), and the reply of the other one was lost by a mistake in the script that made this file.

## The 10 calls of T5, with invented texts

These calls were a test of the connection. **The texts are invented:** a stork that lays four eggs in March, and an answer that says three on purpose. The last three calls tried other settings (more thinking, and limits of 20 and 60 tokens). The score of answer relevancy means nothing here: that test had a fake embedding model, which gives the same vector to every text.

### Faithfulness

```json
{
  "statements": [
    "La cigüeña del parque pone tres huevos.",
    "La cigüeña del parque pone los huevos en marzo."
  ]
}
```

Call 1. Tokens: 378 in, 40 out.

```json
{
  "statements": [
    {
      "statement": "La cigüeña del parque pone tres huevos.",
      "reason": "El contexto indica que la cigüeña pone cuatro huevos, no tres.",
      "verdict": 0
    },
    {
      "statement": "La cigüeña del parque pone los huevos en marzo.",
      "reason": "El contexto menciona explícitamente que la cigüeña pone cuatro huevos en marzo.",
      "verdict": 1
    }
  ]
}
```

Call 2. Tokens: 760 in, 119 out.

Score: 0.50

### Answer accuracy

```json
{
  "rating": 2
}
```

Call 3. Tokens: 583 in, 10 out.

```json
{"rating": 2}
```

Call 4. Tokens: 613 in, 6 out.

Score: 0.50

### Answer relevancy

```json
{
  "question": "Qué hace la cigüeña del parque en marzo?",
  "noncommittal": 0
}
```

Call 5. Tokens: 470 in, 29 out.

Score: 1.00

### Context recall

```json
{
  "classifications": [
    {
      "statement": "Cuatro huevos, en marzo.",
      "reason": "El contexto menciona explícitamente que la cigüeña pone cuatro huevos en marzo.",
      "attributed": 1
    }
  ]
}
```

Call 6. Tokens: 1365 in, 63 out.

Score: 1.00

### Context precision

```json
{
  "reason": "El contexto proporciona exactamente la información necesaria para responder a la pregunta, mencionando que la cigüeña pone cuatro huevos en marzo.",
  "verdict": 1
}
```

Call 7. Tokens: 980 in, 43 out.

Score: 1.00

### Context precision, with the thinking level low

```json
{
  "reason": "The context directly provides the information that the stork lays four eggs in March, which directly answers the question.",
  "verdict": 1
}
```

Call 8. Tokens: 980 in, 38 out.

Score: 1.00

### Context precision, with a limit of 20 tokens

Call 9. No reply: `LengthFinishReasonError Could not parse response content as the length limit was reached`

### Context precision, with a limit of 60 tokens, thinking high

Call 10. No reply: `InternalServerError Error code: 503`
