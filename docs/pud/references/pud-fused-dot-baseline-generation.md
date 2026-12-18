# Fused dot product의 baseline primitive sequence 생성

작성일 2026-12-18. 코드: [`baseline.py`](../../../tools/pud_operation_generator/baseline.py),
[`mig_opt.py`](../../../tools/pud_operation_generator/mig_opt.py),
[`majgraph.py`](../../../tools/pud_operation_generator/majgraph.py).

이 문서는 FP8 fused dot product 하나를 PuD primitive sequence로 바꾸는
baseline 절차를 단계별로 기록한다. baseline은 선행 연구(SIMDRAM, Amarù 등의
MIG 최적화, PRADA)가 제시한 방법만 적용한 것이고, 이 프로젝트가 새로 만든
최적화는 들어 있지 않다. 선행 연구가 정하지 않아 프로젝트가 정한 부분은
[9절](#9-선행-연구와-다른-점)에 모았다.

표기: **[source]** 는 논문에 적힌 내용, **[choice]** 는 프로젝트가 정한
것, **[measured]** 는 이 저장소의 코드로 측정한 값이다.

## 1. 전체 흐름

```mermaid
flowchart TD
    A["회로 기술<br/>AND / OR / NOT gate<br/>(fp8_dot_product)"]
    B["MAJ3 / NOT graph<br/>AND(a,b) = M(a,b,0)<br/>OR(a,b) = M(a,b,1)"]
    C["MAJ node 수 감축<br/>Algorithm 1 (Amarù 등)<br/>FP 단계별로 따로 적용"]
    D["MAJ5 치환<br/>XOR → M5(x,y,z,!m,!m)"]
    E["primitive sequence<br/>node 순서대로, 모든 operand를 복사"]
    F["RowCopy 감축<br/>row 수를 늘리지 않는 범위"]
    G["row 배치<br/>기존 interval allocator"]
    A -->|"SIMDRAM Step 1-1"| B
    B -->|"SIMDRAM Step 1-2"| C
    C -->|"PRADA 5RA"| D
    D -->|"majgraph.emit"| E
    E -->|"SIMDRAM Step 2"| F
    F --> G
```

| 단계 | 함수 | 출처 |
|---|---|---|
| 1. gate → MAJ3/NOT | `majgraph.Graph` | SIMDRAM §4.1 |
| 2. MAJ node 수 감축 | `mig_opt.optimize_blocks` | SIMDRAM Appendix A, Amarù 등 Algorithm 1 |
| 3. MAJ5 치환 | `majgraph.rewrite` | PRADA의 full adder |
| 4. primitive sequence | `majgraph.emit` | PRADA의 primitive |
| 5. RowCopy 감축 | `baseline.reduce_copies` | SIMDRAM §4.2 |

진입점은 `baseline.compile_baseline(describe, blocks=...)` 이다.

## 2. 입력: 회로

`majgraph.fp8_dot_product(format, d)` 가 dot product 하나를 AND/OR/NOT
gate로 기술한다. `d` 는 한 번에 처리하는 element 수다. 결과는 Intel AMX-FP8
(`TDPBF8PS` 계열) 정의와 bit-exact이다.

element마다 ①–④를 수행하고, 마지막에 ⑤를 한 번 수행한다.

| | 단계 | 회로 |
|---|---|---|
| ① | 두 mantissa를 곱한다 | hidden bit를 붙인 뒤 array multiplier |
| ② | 곱을 두 exponent의 합만큼 shift한다 | exponent 합의 bit마다 2:1 선택 한 단 |
| ③ | 두 sign이 다르면 negate한다 | 모든 bit를 sign과 XOR, sign은 ④의 carry-in |
| ④ | fixed-point accumulator에 더한다 | ripple-carry adder |
| ⑤ | 합이 음수이면 negate하고, normalization을 위해 shift한 뒤 rounding한다 | XOR와 +1, leading-one 검출, 2:1 선택 단, 증가기 |

③의 구조(shift한 뒤 전체 폭을 반전하고 +1을 carry-in으로 흡수)는 FloPoCo의
large accumulator, ExSdotp, FPnew의 FMA와 같다 **[source: 각 공개 RTL]**.

회로는 단계가 끝날 때마다 표시를 남긴다(`mark` hook). 2단계가 이 경계를
쓴다.

## 3. 1단계: gate → MAJ3/NOT graph

**[source: SIMDRAM §4.1]** AND와 OR를 입력 하나가 상수인 MAJ3로 바꾼다.

| gate | MAJ3 |
|---|---|
| `AND(a, b)` | `M(a, b, 0)` |
| `OR(a, b)` | `M(a, b, 1)` |
| `NOT(a)` | 반전된 edge (node가 아님) |

`XOR(a, b)` 는 `AND(OR(a, b), NOT(AND(a, b)))` 로 MAJ3 3개가 되고, 교과서식
full adder는 MAJ3 7개가 된다.

## 4. 2단계: MAJ node 수 감축

### 4.1 규칙

**[source: Amarù 등 DAC 2014 §III-B, SIMDRAM Table 4]**

| 이름 | 규칙 |
|---|---|
| C (commutativity) | `M(x,y,z) = M(y,x,z) = M(z,y,x)` |
| M (majority) | `M(x,x,z) = x`, `M(x,!x,z) = z` |
| A (associativity) | `M(x,u,M(y,u,z)) = M(z,u,M(y,u,x))` |
| D (distributivity) | `M(x,y,M(u,v,z)) = M(M(x,y,u),M(x,y,v),z)` |
| I (inverter propagation) | `!M(x,y,z) = M(!x,!y,!z)` |
| R (relevance) | `M(x,y,z) = M(x,y,z[x/!y])` |
| CA (complementary associativity) | `M(x,u,M(y,!u,z)) = M(x,u,M(y,x,z))` |
| S (substitution) | `F = M(v, M(!v, F[v/u], u), M(!v, F[v/!u], !u))` |

`z[x/!y]` 는 z 안의 모든 x를 !y로 바꾼 것이다. SIMDRAM Appendix A의 full
adder 예제(Fig. 15)는 규칙 S의 증명 과정을 그대로 따라간 것이다.

### 4.2 알고리즘

**[source: Amarù 등 Algorithm 1]**

```text
effort 횟수만큼 반복:
    eliminate:  M (왼쪽 → 오른쪽),  D (오른쪽 → 왼쪽)
    reshape:    A,  CA,  R,  S
    eliminate:  M (왼쪽 → 오른쪽),  D (오른쪽 → 왼쪽)
```

- eliminate는 node를 직접 없앤다. D를 오른쪽에서 왼쪽으로 쓰면 MAJ3 3개가
  2개가 된다.
- reshape는 node 사이에 공통 입력을 늘려 다음 eliminate가 더 줄일 수 있게
  한다. S는 graph를 일시적으로 키운다.

`mig_opt.optimize` 가 이 구조다. 규칙 하나가 pass 하나이고, pass는 모든
node를 topological order로 한 번 훑는다. C, M, I는 node를 만들 때
(`Graph.maj`) 항상 적용된다.

### 4.3 논문이 정하지 않아 프로젝트가 정한 것

**[choice]** 논문은 reshape 규칙을 어느 node에 적용할지, S의 두 변수를
어떻게 고를지, 결과가 커지면 되돌리는지를 정하지 않는다. 저자의 도구는
공개되어 있지 않다.

| 규칙 | 적용 조건 |
|---|---|
| D (오른쪽 → 왼쪽) | node가 줄 때 |
| A, CA | node가 줄 때. 또는 늘지 않으면서, 안쪽 node로 들어가는 operand가 나가는 operand보다 안쪽 node의 다른 operand와 공통 입력이 많을 때 |
| R | z 전체에서 치환했을 때 node가 줄 때 |
| S | 입력 3개 이하인 부분 회로에서 모든 입력 쌍 (v, u)를 시도해 가장 작은 형태를 고른다. 그 형태가 원래보다 작고, graph에서 더하는 node가 없애는 node보다 많지 않을 때 |
| 반복 | effort 3. 반복 중 가장 작았던 graph를 결과로 쓴다 |

S에서 더하는 수와 없애는 수가 같은 경우를 허용하는 이유: 교과서식 full
adder에서는 carry를 먼저 바꿔야 sum이 그것을 공유할 수 있다.

### 4.4 FP 단계별 적용

**[choice]** 알고리즘을 graph 전체가 아니라 2절의 단계마다 따로 적용한다
(`mig_opt.optimize_blocks`). 다른 단계에서 온 신호는 그 단계의 입력으로
본다. SIMDRAM도 연산 하나(예: full adder)의 graph를 따로 최적화한다.

**[measured]** E4M3, element 4개:

| | MAJ node 수 | 실행 시간 (CK) | 임시 row |
|---|---:|---:|---:|
| 감축 전 | 3,628 | | |
| graph 전체에 적용 | 3,158 | 342,658 | 121 |
| 단계별로 적용 | 2,899 | 320,576 | 51 |

E5M2에서도 같다(graph 전체 545,813 CK와 241 row, 단계별 502,424 CK와 111
row). E4M3의 단계는 52개이고 구조가 서로 다른 것은 25개다. 같은 구조는 한
번만 최적화한다.

### 4.5 예: full adder

감축 전 (MAJ3 7개):

```mermaid
flowchart BT
    A([A]); B([B]); C([C])
    n4["n4 = OR(A, B)"]
    n5["n5 = AND(A, B)"]
    n6["n6 = AND(n4, !n5)<br/>= A xor B"]
    n7["n7 = OR(C, n6)"]
    n8["n8 = AND(C, n6)"]
    n9["n9 = AND(n7, !n8)<br/>= sum"]
    n10["n10 = OR(n5, n8)<br/>= carry"]
    A --> n4; B --> n4; A --> n5; B --> n5
    n4 --> n6; n5 -.->|NOT| n6
    C --> n7; n6 --> n7; C --> n8; n6 --> n8
    n7 --> n9; n8 -.->|NOT| n9
    n5 --> n10; n8 --> n10
```

감축 후 (MAJ3 3개, 규칙 S가 6번 적용됨):

```mermaid
flowchart BT
    A([A]); B([B]); C([C])
    n5["n5 = M(A, B, C)<br/>= carry"]
    n4["n4 = M(!A, B, C)"]
    n6["n6 = M(A, n4, !n5)<br/>= sum"]
    A --> n5; B --> n5; C --> n5
    A -.->|NOT| n4; B --> n4; C --> n4
    A --> n6; n4 --> n6; n5 -.->|NOT| n6
```

SIMDRAM Fig. 15의 결과(MAJ3 3개)와 같다. Amarù 등 Fig. 2(a)의 예
`M(x, M(x,!z,w), M(x,y,z))` 도 3개에서 0개(`x`)로 줄어든다. 둘 다 테스트에
들어 있다.

## 5. 3단계: MAJ5 치환

### 5.1 형태

**[source: PRADA]** PRADA는 5개 row를 동시에 activate하는 5RA(MAJ5)로 full
adder의 sum을 만든다.

```text
m   = M(x, y, z)                  carry
sum = M5(x, y, z, !m, !m)         x xor y xor z
```

`majgraph.rewrite` 는 graph의 각 node에 대해 입력 3개 이하인 부분 회로가
계산하는 함수를 확인하고, XOR이면 위 형태로 바꾼다.

| 부분 회로의 함수 | 바꾼 결과 |
|---|---|
| `x xor y xor z` (같은 입력의 MAJ3가 graph에 있을 때) | `M5(x, y, z, !m, !m)` |
| `x xor y` | `M5(x, y, 0, !m, !m)`, `m = M(x, y, 0)` |
| 입력 3개의 MAJ3 | `M(x, y, z)` |
| 입력 2개의 AND/OR | `M(x, y, 0)` / `M(x, y, 1)` |

**[choice]** 바꿀 곳을 찾는 방법(부분 회로의 truth table 비교)은 logic
synthesis의 일반 기법이고, SIMDRAM이나 PRADA에 적힌 절차가 아니다. `x xor y`
에 같은 형태를 쓰는 것은 PRADA의 식에 `z = 0` 을 넣은 것이다.

### 5.2 carry 선택

2단계를 거친 full adder에는 같은 입력의 MAJ3가 둘 있다(4.5절의 n5와 n4).
sum의 `m` 으로 n4를 고르면 n4와 n5가 둘 다 남는다. 그래서 `m` 은 쓰이는
곳이 가장 많은 것(다음 bit도 쓰는 carry)으로 고르고, 같으면 반전된 입력이
적은 것으로 고른다 (`rewrite(..., carry="shared")`).

**[measured]** 8-bit adder:

| | primitive | CK |
|---|---|---:|
| 먼저 나온 MAJ3를 고름 | TRA 14, 5RA 8, NOT_COPY 14, NOT 6 | 5,026 |
| carry를 고름 (baseline) | TRA 8, 5RA 8, NOT_COPY 8 | 3,131 |
| MAJ3만 사용 (3단계 없음) | TRA 24, NOT 15 | 4,686 |

### 5.3 예: full adder

```mermaid
flowchart BT
    A([A]); B([B]); C([C])
    n5["n5 = M(A, B, C)<br/>= carry"]
    n6["n6 = M5(A, B, C, !n5, !n5)<br/>= sum"]
    A --> n5; B --> n5; C --> n5
    A --> n6; B --> n6; C --> n6
    n5 -.->|"NOT, 두 번"| n6
```

## 6. 4단계: primitive sequence

### 6.1 primitive

**[source: PRADA, 저장소의 timing decision]**

| primitive | 동작 | 시간 (CK) |
|---|---|---:|
| `RowCopy(src, dst...)` | src를 여러 row에 복사 | 56 + 5 × (dst 수) |
| `TRA(a, b, c)` | 세 row에 MAJ3 결과를 쓴다 | 66 |
| `5RA(a, b, c, d, e)` | 다섯 row에 MAJ5 결과를 쓴다 | 76 |
| `NOT(a)` | row를 반전 | 99 |
| `NOT_COPY(src, dst...)` | 반전한 값을 다른 row에 쓴다 | 99 + 5 × (dst 수) |

request마다 1 CK가 더 붙는다. tCK는 0.833 ns이다. TRA와 5RA는 입력 row를
결과로 덮어쓴다.

### 6.2 규칙

`majgraph.emit` 은 node를 순서대로 실행하고, 실행 전에 모든 operand를 새
row로 복사한다. 이 단계의 결과가 "copy 감축 전" sequence다.

- 일반 node: operand마다 `RowCopy` (반전된 operand는 `RowCopy` 뒤 `NOT`),
  그 뒤 `TRA` 또는 `5RA`.
- carry와 sum이 짝을 이루는 full adder는 PRADA의 sequence로 낸다.

**[measured]** full adder 하나 (`A`, `B`, `C` → `R0` = sum, `R1` = carry):

```text
RowCopy   A  → t0, t1
RowCopy   B  → t2, t3
RowCopy   C  → t4, t5
TRA       t0, t2, t4            carry (세 row 모두에 남는다)
NOT_COPY  t2 → t6               !carry
5RA       t1, t3, t5, t2, t6    sum
RowCopy   t1 → R0
RowCopy   t0 → R1
```

## 7. 5단계: RowCopy 감축

### 7.1 세 가지 변환

**[source: SIMDRAM §4.2, Algorithm 1]**

| 변환 | 내용 | SIMDRAM의 대응 |
|---|---|---|
| 그대로 쓰기 | 임시 row를 복사하는데 그 row가 뒤에서 다시 쓰이지 않으면, 복사를 없애고 원래 row를 쓴다 | Algorithm 1 Case 2 (부모 node의 결과 row를 그대로 사용) |
| 결과 row 재사용 | TRA/5RA는 결과를 3개/5개 row에 남긴다. 그 결과를 복사해야 할 때, 남는 결과 row를 대신 쓴다 | Algorithm 1 Case 2 |
| copy 합치기 | source가 같은 copy를 앞의 copy에 합쳐 destination이 여러 개인 copy 하나로 만든다 | coalescing Case 1 |

### 7.2 row 수 조건

**[choice]** 첫째 변환은 row가 살아 있는 구간을 늘리지 않는다. 둘째와
셋째는 row를 더 오래 살려 둔다. 그래서 둘째와 셋째는 **동시에 살아 있는
row 수가, 첫째 변환만 적용했을 때의 최댓값을 넘지 않는 범위**에서만
적용한다. SIMDRAM은 이미 있는 compute row 안에서 합치고 row를 더 요구하지
않는다. 여기서는 합치지 않아도 필요한 row가 "이미 있는 row"에 해당한다.

- 적용 순서는 program 순서대로의 greedy이다. 결과 row를 먼저 시도하고, 그
  다음 가장 가까운 앞쪽 copy에 합친다.
- copy 하나의 destination 수에는 상한이 없다. timing decision이 destination
  수에 비례하는 비용만 두고 최댓값을 두지 않기 때문이다.

### 7.3 예: 2:1 선택 `E ? X : Y`

감축 전 (14개):

```text
RowCopy  0 → t0
RowCopy  E → t1
RowCopy  X → t2
TRA      t0, t1, t2          AND(E, X)
RowCopy  0 → t3
RowCopy  E → t4
NOT      t4
RowCopy  Y → t5
TRA      t3, t4, t5          AND(!E, Y)
RowCopy  1 → t6
RowCopy  t0 → t7
RowCopy  t3 → t8
TRA      t6, t7, t8          OR
RowCopy  t6 → R0
```

감축 후 (11개):

```text
RowCopy  0 → t0, t3          copy 합치기
RowCopy  E → t1
RowCopy  X → t2
TRA      t0, t1, t2
RowCopy  E → t4
NOT      t4
RowCopy  Y → t5
TRA      t3, t4, t5
RowCopy  1 → t6
TRA      t6, t0, t3          그대로 쓰기 (t7, t8이 없어짐)
RowCopy  t6 → R0
```

## 8. 결과

모두 **[measured]**, CK 모델 기준, column 하나.

### 8.1 dot product 하나

| | E4M3 2개 | 4개 | 8개 | 16개 | E5M2 2개 | 4개 | 8개 | 16개 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 실행 시간 (CK) | 204,324 | 320,576 | 553,767 | 1,017,911 | 337,554 | 502,424 | 832,862 | 1,491,137 |
| primitive 수 | 2,727 | 4,290 | 7,426 | 13,661 | 4,494 | 6,687 | 11,085 | 19,836 |
| 임시 row | 49 | 51 | 52 | 53 | 109 | 111 | 112 | 113 |
| copy 감축 전 대비 | ×0.519 | ×0.548 | ×0.574 | ×0.592 | ×0.500 | ×0.534 | ×0.568 | ×0.592 |

열은 dot product 하나에 들어가는 element 수다.

### 8.2 MAJ5와 copy destination 상한의 효과

element 4개, CK:

| | E4M3 | E5M2 |
|---|---:|---:|
| MAJ3만, copy destination 최대 3개 | 386,590 | 613,522 |
| MAJ3만, 상한 없음 | 370,838 | 580,013 |
| baseline (MAJ5 포함, 상한 없음) | 320,576 | 502,424 |

`compile_baseline(maj5=False)` 와 `max_destinations=3` 으로 재현한다.

### 8.3 FP 단계별 비중 (baseline)

| | E4M3 2개 | 4개 | 8개 | E5M2 2개 | 4개 | 8개 |
|---|---:|---:|---:|---:|---:|---:|
| ② alignment shift | 16.5 % | 22.1 % | 26.4 % | 11.9 % | 16.8 % | 20.8 % |
| ⑤ normalization shift | 28.5 % | 18.8 % | 11.3 % | 35.0 % | 23.9 % | 14.7 % |
| ③, ⑤ negate | 24.8 % | 24.8 % | 24.8 % | 27.1 % | 28.6 % | 29.8 % |
| **shift + negate** | **69.8 %** | **65.7 %** | **62.5 %** | **74.0 %** | **69.3 %** | **65.3 %** |
| ④ fixed-point 누적 | 12.5 % | 16.8 % | 20.4 % | 13.8 % | 19.4 % | 24.1 % |
| ① mantissa 곱셈 | 4.6 % | 6.1 % | 7.0 % | 1.4 % | 1.9 % | 2.3 % |

negate 항목에는 ⑤의 +1 덧셈이 포함되어 있다. 나머지(operand 분해, exponent
덧셈, leading-one 검출, rounding)는 합쳐서 8–13 %다.

### 8.4 GEMV

Ramulator2 시뮬레이션, subarray 512 row, llama3.1-8b shape, d/u decode step
(ms):

| element 수 × 묶음 수 | E4M3 copy 감축 전 | E4M3 baseline | E5M2 copy 감축 전 | E5M2 baseline |
|---|---:|---:|---:|---:|
| 2 × 2 | 10.73 | 7.90 | 15.09 | 10.10 |
| 2 × 4 | 15.32 | 9.98 | 들어가지 않음 | 들어가지 않음 |
| 4 × 2 | 11.05 | 7.34 | 16.08 | 9.95 |
| 8 × 1 | 9.60 | 6.72 | 13.16 | 8.72 |

"copy 감축 전" 열은 기존 `majgraph.compile_circuit` 그대로이고 2단계가
들어가 있지 않다.

## 9. 선행 연구와 다른 점

| 항목 | 선행 연구 | 여기서 |
|---|---|---|
| compute row | SIMDRAM: subarray당 6개, phase 단위로 나눠 배치 | 제한 없음. 필요한 만큼 임시 row를 쓴다 |
| NOT | SIMDRAM: DCC row에 복사하면 반전된다 | NOT / NOT_COPY primitive (99 CK) |
| copy destination | SIMDRAM: 최대 3개 row | 상한 없음 |
| coalescing Case 2 (MAJ 뒤의 copy를 한 command로) | SIMDRAM에 있음 | 적용하지 않음 (해당 primitive 없음) |
| n-bit 일반화 | SIMDRAM: 1-bit graph를 loop로 반복 | 전체 회로를 펼쳐서 처리 |
| 2단계의 적용 조건 | Amarù 등: 정하지 않음 | 4.3절 |
| 2단계의 적용 범위 | 연산 하나의 graph | FP 단계별 (4.4절) |
| MAJ5를 쓸 곳 | PRADA: full adder | XOR 전체 (5.1절) |

2단계의 목적은 MAJ node 수이고 NOT은 세지 않는다. 여기서는 NOT이 가장 비싼
primitive인데, 이 차이는 그대로 두었다.

baseline에 넣지 않은 것: shift의 선택 bit를 `M5(x, y, t, t, 1)` 로 만드는
것처럼 MAJ5를 XOR 밖에서 쓰는 것, 임시 row를 더 써서 copy를 더 합치는 것,
negate를 shift 전에 하는 것. 이들은 선행 연구에 없는 최적화다.

## 10. 검증과 재현

- FP8 dot product(E4M3, E5M2, element 4개)가 `amx_fp8_reference.py` 와
  bit-exact이다. 2단계를 graph 전체에 적용한 경우와 단계별로 적용한 경우
  모두 확인한다.
- INT8 덧셈과 곱셈은 모든 입력 쌍에서 확인한다(MAJ3만 쓴 경우 포함).
- 2단계는 원래 graph와 같은 출력을 내는지 random 입력으로 확인한다.

```bash
export PYTHONPATH=$PWD/python:$PWD
python3 -m pytest tools/pud_operation_generator/tests/test_mig_opt.py \
                  tools/pud_operation_generator/tests/test_baseline.py
python3 -m tools.pud_operation_generator.baseline_report --d 2 4 8 16
python3 -m tools.pud_du_generator.baseline_gemv --out build/pud-du-baseline --rows 512
```

## 11. 출처

- Hajinazar, Oliveira 등, "SIMDRAM: A Framework for Bit-Serial SIMD Processing
  Using DRAM", ASPLOS 2021. §4.1, §4.2, Appendix A, B.
- Amarù, Gaillardon, De Micheli, "Majority-Inverter Graph: A Novel
  Data-Structure and Algorithms for Efficient Logic Optimization", DAC 2014.
  §III-B, Algorithm 1. 확장판: IEEE TCAD 35(5), 2016.
- Shin 등, PRADA, ICCAD 2024. 저장소의 정리:
  [pud-primitives](pud-primitives.md),
  [pud-prada-commands-and-timing](../decisions/pud-prada-commands-and-timing.md).
- Intel Architecture Instruction Set Extensions Programming Reference,
  319433-062, AMX-FP8.
