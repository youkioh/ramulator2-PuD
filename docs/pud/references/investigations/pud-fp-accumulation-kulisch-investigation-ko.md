# FP ADD Predication 비용, Masked-Write 하드웨어, Kulisch 방식 누산 — Investigation (한국어판)

Status: Working investigation (snapshot 2026-12-16)

- 이 문서는 [영문 원본](pud-fp-accumulation-kulisch-investigation.md)의 한국어
  번역본입니다.
- 이 문서는 탐색 기록입니다. 여기 있는 어떤 내용도 accepted 프로젝트 결정이
  아닙니다.
  - 아래 대안들은 [Decision gates](#15-decision-gates)에 나열된 accepted
    decision을 변경합니다.
  - 채택하려면 먼저 사용자 승인이 필요합니다.
- 근거 출처:
  - 산술 동작: 현재 생성기
    ([`tools/pud_operation_generator/fp8.py`](../../../../tools/pud_operation_generator/fp8.py))
  - primitive timing: accepted
    [PRADA command and timing decision](../../decisions/pud-prada-commands-and-timing.md)
  - GEMV 구조: accepted
    [GEMV/GEMM workload decision](../../decisions/pud-gemv-gemm-workload.md)
- 근거 분류:
  - **[sim]**: canonical DDR4 구성으로 Ramulator2를 실행한 결과입니다.
  - **[model]**: primitive별 CK 분석 모델입니다. Ramulator로 검증했으며,
    직렬 chain에서 시뮬레이션 값 = 분석 값 + Request당 1 CK입니다.
  - **[exact]**: lane 병렬 실행으로 확인한 bit-exact 기능 검증입니다.
  - **[hyp]**: 비용을 가정한 가상의 primitive나 회로입니다.
  - **[lit]**: 이 repository에 없는 외부 문헌입니다. 별도 언급이 없으면
    [lit] 수치는 저자들의 모델 추정치입니다.
  - **[est]**: 명시한 가정 위에 세운 시스템 수준 parametric 추정입니다
    (13절). 시뮬레이션이 아닙니다.
- 여기서 사용한 프로토타입 생성기, 검사기, 시뮬레이션 harness는
  [`experiments/fp_accumulation/`](../../../../experiments/fp_accumulation/)에 있습니다. 그 README에 script와 절의
  대응이 정리되어 있습니다. 탐색용 코드이며 생성기나 시뮬레이터를 바꾸지
  않습니다.

## 1. 현재 FP ADD와 predication 비용

### 1.1 Dataflow

생성기는 PRADA Figure 6의 흐름을 따릅니다.

- 피연산자는 bit-serial 배치입니다. bitline마다 element가 하나씩 있고, bit는
  row에 저장됩니다.
- 모든 row 연산은 모든 lane에 동시에 적용됩니다.
- lane마다 지수가 다릅니다.

| 단계 | 동작 |
|---|---|
| ADD.1 | 부호 있는 지수 차이 `d = eL − eR`을 구합니다(E+1 bit add). `2F+3`개의 one-hot predicate(`d>F`, `d=F … −F`, `d<−F`)를 만듭니다. |
| ADD.2 | `2F+3`개 후보 중에서 정렬된 significand(`F+2` bit, hidden 1은 항상 1)와 공통 지수를 `case_select`로 고릅니다. shift가 F보다 크면 작은 쪽 피연산자를 버립니다(bounded alignment). |
| ADD.3 | 정렬된 각 피연산자를 자기 부호에 따라 조건부 2의 보수로 바꿉니다. |
| ADD.4 | 부호 있는 덧셈을 합니다(`F+3` bit). |
| ADD.5 | 합의 부호에 따라 조건부 2의 보수를 취해 크기(magnitude)를 구합니다. |
| ADD.6 | 크기에 대해 leading-one predicate를 만듭니다. |
| ADD.7–8 | fraction bit(truncation, RNE 없음)와 지수 보정값을 `case_select`로 고르고, 보정값을 공통 지수에 더한 뒤, non-zero flag로 지수를 mask합니다. |

- 이 ADD는 subnormal, Inf, NaN을 처리하지 않습니다.
- 지수는 `2^E`로 wrap됩니다.
- repository validation은 결과 field가 범위 안에 드는 쌍에서
  `fp8_add_reference`와 비교합니다.

### 1.2 선택(selection)이 비싼 이유

`case_select`는 각 후보를 predicate와 AND한 뒤 그 결과들을 OR합니다. 현재
primitive로는 다음과 같은 비용이 듭니다.

- AND는 `MAJ(a,b,0)`, OR는 `MAJ(a,b,1)`입니다.
- TRA/5RA는 destructive이므로, 모든 피연산자를 먼저 RowCopy로 보호해야
  합니다.
- multiplexer는 threshold 함수가 아닙니다. 그래서 2:1 선택 하나에 MAJ가 최소
  3개 필요합니다.
- `Builder.select`(2:1 mux)는 bit당 primitive 14개가 들고, 그중 10개가
  RowCopy입니다. 이는 921 CK ≈ 0.77 µs per bit입니다 **[model]**.

### 1.3 측정 비용

직렬 연산 1회, DDR4_2400R 기준 **[sim]**:

| 연산 | Primitive 수 | 지연 | Predication 비중 | Predication 제외 시 |
|---|---:|---:|---:|---:|
| E2M1 ADD | 481 | 27.3 µs | 48.3 % | 14.1 µs (×1.94 느려짐) |
| E5M2 ADD | 1,045 | 58.2 µs | 65.6 % | 20.0 µs (×2.91) |
| E4M3 ADD | 1,331 | 73.5 µs | 68.9 % | 22.8 µs (×3.22) |
| E5M2 / E4M3 MUL | 326 / 318 | 18.2 / 18.1 µs | ≈0 % | — |

- "Predication 제외 시"는 시뮬레이션 stream에서 predication primitive를 뺀
  값입니다. 동작하는 adder가 아니라 하한값입니다.
- E4M3 지연 구성:
  - `case_select`(ADD.2/7/8): ≈50 % (그중 ADD.2가 42 %)
  - predicate 생성: ≈19 % (그중 ADD.1이 14 %)
  - 조건부 2의 보수: ≈23 %
  - 정수 add: ≈8 %
- predication primitive 946개 중 696개가 보호용 RowCopy입니다.
- FP MUL에는 사실상 predication이 없습니다. PRADA Figure 7은
  overflow/underflow와 zero/Inf를 AND/OR mask로 처리합니다.

### 1.4 PRADA가 predication 구현을 요구하는가?

요구하지 않습니다.

- PRADA §5.3은 FP ADD를 "using if and else statements to avoid the
  complexity in representation"으로 표기한다고 설명합니다.
- 논문이 정하는 것은 동작입니다. bounded alignment, 2의 보수 덧셈, 경우별
  정규화를 정하고, 분기를 gate 수준으로 어떻게 lowering할지는 정하지
  않습니다.
- one-hot predicate + `case_select` lowering은 생성기가 자체적으로 유도한
  방식입니다.
  - [`tools/pud_operation_generator/README.md`](../../../../tools/pud_operation_generator/README.md)는
    Figure 6의 흐름만 인용합니다.
  - 이 lowering을 강제하는 accepted decision은 없습니다.

그래도 lane마다 다른 데이터에 따라 고르는 선택은 일부 본질적으로 남습니다.
uniform control 아래에서 lane별 지수가 다르기 때문입니다. 이 비용을 줄이는
길은 세 가지입니다.

- 다른 lowering (2–3절)
- 새 하드웨어 (4절)
- 다른 표현 방식: Kulisch(5–10절, 12절), block exponent나 shared exponent

## 2. 현재 primitive 안에서의 완화 기법 (O1–O3)

모든 변형은 모든 입력 쌍에서 생성기 ADD와 bit-exact입니다 **[exact]**.
지연은 **[model]** 기준입니다.

- **O1: MAJ5 reduction**
  - 생성기는 다입력 OR/AND를 2입력 MAJ3의 연쇄로 만듭니다.
  - O1은 `OR3 = MAJ5(a,b,c,1,1)`, `AND3 = MAJ5(a,b,c,0,0)`을 써서 5RA 한
    번에 입력 3개를 처리합니다.
  - reduction과 `case_select` 항들의 OR에 적용합니다.
- **O2: log-shifter 정렬**
  - `2F+3`개 one-hot predicate와 `(2F+3)`-way `case_select`(ADD.1–2)를
    대체합니다.
  - 동작 순서:
    1. `|d|`를 구하고, `d`의 부호로 한 번 swap합니다.
    2. 작은 significand를 `ceil(log2(F+1))`개의 조건부 단계로 shift합니다.
       단계 `i`는 `|d|`의 bit `i`에 따라 "2^i만큼 shift"와 "유지" 중 하나를
       고릅니다.
    3. `|d|`의 상위 bit 중 하나라도 1이면 saturation mask로 피연산자를 0으로
       만듭니다.
  - 동작(semantics)은 바뀌지 않습니다.
- **O3: copy 최적화 (trace 후처리)**
  - (a) 곧 소멸하는 임시 row는 복사하지 않고 그대로 재사용합니다.
  - (b) 같은 source의 copy들을 하나의 multi-destination RowCopy로
    합칩니다(`61k` CK 대신 `56+5k` CK). 합치는 범위는 primitive 16개
    window로 제한해 row 압박을 억제합니다.

| | E4M3 ADD | E5M2 ADD |
|---|---:|---:|
| 현재 | 73.5 µs, peak 30 live row | 58.2 µs, peak 25 |
| O1+O2+O3 (window 16) | 37.9 µs (−48 %), peak 27 | 34.1 µs (−41 %), peak 26 |
| O1+O2+O3 (window 제한 없음) | 33.9 µs (−54 %), peak 257 | 30.5 µs (−48 %), peak 223 |

O3의 이득은 accepted된 선형 RowCopy destination 비용(destination당 +5 CK)에
의존합니다. 동시 destination 수의 물리적 한계는 검증되지 않았습니다.

## 3. 재구성한 FP ADD dataflow (새 하드웨어 없음)

`_build_fp8_add`(1.1절)와 동작은 같습니다. 선택을 싸게 만드는 대신, 선택
자체를 대부분 없앱니다.

| 단계 | 동작 | 제거되는 것 |
|---|---|---|
| 1. 비교 | E+F bit 크기에 대해 `ge = (|L| ≥ |R|)`를 구합니다. carry만 계산하는 chain `c ← MAJ(a, ¬b, c)`로, bit당 TRA 1회이고 sum bit는 만들지 않습니다. | — |
| 2. Swap | `ge`로 큰 쪽/작은 쪽 fraction, 큰 쪽/작은 쪽 지수, 큰 피연산자의 부호를 정합니다. | — |
| 3. \|d\| | `e_big − e_small`(E bit unsigned 뺄셈, 항상 0 이상) | 부호 있는 `d`, `\|d\|` 부호 반전 |
| 4. 정렬 | 작은 피연산자의 F+1개 row에 in-place log shifter(`F.bit_length()` 단계)를 적용한 뒤 saturation합니다. | one-hot predicate, ADD.2 `case_select` |
| 5. 실효 연산 | `eff = sL ⊕ sR` | — |
| 6. 조건부 반전 | `X = small ⊕ eff`(피연산자 하나만) | ADD.3의 반전 두 번 중 한 번 |
| 7. 덧셈 | `F+2` bit에서 `m = big + X + eff`. `|big| ≥ |small|`이므로 `m`은 항상 0 이상입니다. | ADD.5 반전 |
| 8. Overwrite 정규화 | lead 위치 `L = 0 … F+1`을 오름차순으로 돌며, `m[L]`을 mask로 해당 경우의 fraction bit, 지수 delta, "zero" flag를 씁니다. 나중(더 높은) `L`이 앞의 값을 덮어쓰므로 가장 높은 1이 최종적으로 남습니다. | leading-one predicate, ADD.7/8 `case_select` |
| 9. 지수 | `e_big + delta`(E bit). zero flag로 지수와 부호를 지웁니다. | — |

**동치 논증**

- 지수가 다르면, 지수가 큰 피연산자가 크기도 큽니다. 따라서 swap 방향이
  reference의 정렬 방향과 같습니다.
- 지수가 같으면 shift가 없고, 덧셈은 교환 법칙이 성립합니다.
- `big − trunc(small)`이 0이 되는 것은 정확히 상쇄되는 경우뿐입니다. 이때
  reference는 부호 0, 지수 0을 반환하고, 9단계가 이를 재현합니다.

**측정 결과**

- 모든 입력 쌍에서 생성기 ADD와 bit-exact입니다 **[exact]**. E4M3와 E5M2는
  각 65,536쌍, E2M1은 256쌍입니다.
- 생성기 ADD 자체도 모든 `fields_fit` 쌍에서 `fp8_add_reference`와
  일치합니다.

현재 primitive만으로 구현한 경우의 지연입니다 **[model]**. 모든 선택을 mask당
`¬p` 하나를 공유하는 MAJ mux로 만들고, O3를 적용했습니다. 최적화한 trace는
모든 입력 쌍에서 bit-exact입니다 **[exact]**.

| | E4M3 ADD | E5M2 ADD |
|---|---:|---:|
| 현재 | 73.5 µs | 58.2 µs |
| O1+O2+O3 | 37.9 µs | 34.1 µs |
| 재구성, 새 하드웨어 없음 (+O3) | **29.8 µs (×2.47)** | **26.9 µs (×2.16)** |

즉 현재 primitive로 얻은 최선의 측정 결과는 29.8 / 26.9 µs입니다.

정정 (2026-12-15): 이전 snapshot은 31.5 / 28.5 µs로 보고했습니다.
- 그 trace는 dead-copy renaming이 transitive하지 않은 copy 최적화 pass에서
  나온 것입니다.
- 새 하드웨어 없는 emulation은 같은 row에 여러 번 쓰는데, 이 pass가 그런
  row의 이름을 잘못 바꿨습니다. 그래서 최적화한 trace는 기능적으로 맞지
  않았고, exactness는 pass 이전 trace에서만 확인했었습니다.
- renaming을 transitive하게 고치면 최적화한 trace가 exact하며 조금 더
  빠릅니다.
- masked-hardware trace는 처음부터 pass 이후에 검증했으므로 영향이
  없습니다.

## 4. Masked-write 하드웨어 **[hyp]**

### 4.1 Primitive

| Primitive | 의미 | 가정 비용 |
|---|---|---|
| `LDM(src)` | bitline별 mask latch ← row `src` | 61 CK (mask row로의 RowCopy) |
| `LDMN(src)` | mask ← ¬row `src` | 104 CK (NOT_COPY와 유사) |
| `MCOPY(src,dst)` | mask = 1인 lane에서 `dst ← src`, 나머지 lane은 `dst` 유지 | M = 61 / 80 / 100 CK |

- 2:1 선택은 `RowCopy(no→dst); MCOPY(yes→dst)`가 됩니다. `no`가 더 이상 쓰지
  않는 임시 row이면 `MCOPY(yes→no)` 하나로 끝납니다.
- `LDM` 하나는 같은 predicate를 쓰는 모든 bit가 공유합니다.
- 결과적으로 bit당 비용은 921 CK에서 61–161 CK로 줄어듭니다.
- `MCOPY`의 destination은 하나뿐입니다. destination을 둘로 하면, 두 번째
  destination의 mask-off lane에 첫 번째 destination의 이전 값이 들어가기
  때문입니다.

### 4.2 회로 개요와 동작

**제외한 방식: 모든 sense amplifier에 static latch와 gating 추가**

- 일반 BLSA는 대략 9–13개 transistor로 구성됩니다. cross-coupled latch 4,
  equalize/precharge 3, column select 2, isolation 2–4입니다.
- 여기에 bitline당 ~10개를 더하면 SA가 거의 두 배가 되어, bitline pitch에
  들어가지 않을 가능성이 큽니다.

**제안 방식: mask row + column 선택적 precharge**

- **구조**
  - subarray마다 array 가장자리에 gain cell(2T1C/3T)로 된 mask row를 하나
    둡니다.
  - 각 mask cell의 storage node가 추가 precharge transistor의 gate를
    구동합니다. 이 transistor는 bitline을 VDD/2에 연결합니다.
  - mask는 일반 row처럼 씁니다. 즉 `LDM`은 mask row로의 RowCopy입니다.
- **`MCOPY(src, dst)` 동작 순서**
  1. `ACT_s(src)`: SA가 `src`를 latch합니다.
  2. BLSA를 끕니다. 기존 전역 제어로 하므로 column별 SA 제어는 필요 없습니다.
     bitline은 C_BL에 rail 전압을 유지합니다.
  3. 전역 MASKPRE 펄스를 줍니다. mask-0 column은 VDD/2로 precharge되고,
     mask-1 column은 rail 전압을 유지합니다.
  4. `ACT(dst)` 후 SA를 다시 켭니다.
     - mask-1 column: C_BL ≫ C_cell이므로 rail 값이 우세하여 `dst`에
       써집니다.
     - mask-0 column: 일반 activation과 같아서, 이전 `dst` 값을 sense하고
       복원합니다.
  5. `PRE`.

**PRADA와의 관계 (§4.1, Figure 4–5)**

- PRADA의 NOT은 이미 BLSA를 끄고 한쪽 bitline을 precharge합니다. 이때
  reference bitline은 floating 상태로 반전값을 유지합니다.
- PRADA는 EQ 제어도 BL용과 BL-bar용으로 분리합니다.
- 따라서 여기서 쓰는 "SA를 끈 floating 상태"는 PRADA가 이미 의존하는 상태와
  같습니다.
- 새로운 요소는 PRADA의 split precharge를 쪽(side) 단위에서 column 단위로
  확장한 것입니다.

**미해결 회로 위험**

1. **이웃 column의 상태 혼재**
   - 같은 subarray 안에서 이웃 column끼리 상태가 다릅니다. 예를 들어 floating
     rail column 옆에서 precharge된 column이 작은(~VDD/10) 신호를 sense합니다.
   - PRADA에서 precharge되는 bitline과 floating bitline은 서로 다른
     subarray에 있습니다.
   - PuDGhost는 실제 chip의 PuD에서 column 간 간섭을 보고했습니다.
2. **Offset cancellation**
   - mask-0 column은 작은 `dst` 신호를 다시 sense합니다.
   - PRADA는 이런 첫 activation에 offset cancellation(OC)을 요구합니다.
   - 그런데 OC는 bitline 전압을 바꾸므로, floating 상태의 mask-1 column을
     손상시킬 수 있습니다.
3. **Layout과 전원**
   - mask cell은 array 안에서 VDD/2 공급선이 필요하고, 규칙적인 array 배치를
     깨뜨립니다.
   - Ambit의 DCC나 migration cell보다 침습적입니다.
4. **지연**
   - 단계가 늘어나므로 `MCOPY`는 RowCopy보다 깁니다.
   - 시퀀스가 NOT_COPY와 비슷하므로 M = 80–100 CK가 더 현실적인 범위입니다.

### 4.3 cell/array를 수정한 선행 연구와의 비교 **[lit]**

| 연구 | 수정 내용 | 보고된 면적 | 관련성 |
|---|---|---|---|
| Ambit (MICRO'17) | subarray당 2T1C DCC row 몇 개 | chip의 ~1 % (저자 추정) | 구조적으로 가장 가까움: 특수 row |
| Shifting in-DRAM (arXiv 2602.24269, 2026) | subarray 위/아래에 migration-cell row | <1–2 % (논문 안에서도 불일치) | row 기반 수정. LTSPICE Monte Carlo에서 변동 ±5 % 시 shift 실패 0.5 %, ±10 % 시 14 % |
| ELP2IM (HPCA'20) | SA가 조절하는 pseudo-precharge 상태, cell 변경 없음 | 작음 (제어) | 비표준 precharge 상태의 선례 (전역 제어이며 column 단위 아님) |
| pLUTo (MICRO'22) | bitline별 matchline 제어 switch: 실제 masked/조건부 copy | chip의 GSA 10.2 %, BSA(switch+FF) 16.7 %, GMC(2T1C) 23.1 % | column 단위 masked write 설계로 찾은 유일한 사례. SA 영역에 구현 |
| DRISA (MICRO'17) | 3T1C cell / SA logic + latch | 1T1C 계열 34–60 %, 3T1C ~6.8 % "vs 8Gb DRAM"으로 인용됨 | bitline별 logic은 비쌈. 원 논문에 접근하지 못해 기준(chip인지 SA인지, iso-capacity인지 iso-area인지)을 검증하지 못함. 6.8 %는 cell 면적 ~5배와 모순됨 |
| LISA (HPCA'16) | 전역 제어되는 bitline별 isolation transistor | die의 0.8 % | 제어가 전역이면 bitline별 transistor도 저렴함 |
| MIMDRAM | mat isolation transistor, latch, mat selector | chip의 1.11 % | mat 단위 제어는 저렴하지만, mat 안에서 predicate이 같아야 함 |
| SIMDRAM (ASPLOS'21) | 수정 없음. MAJ/NOT으로 if-then-else 구현 | — | 현재 생성기와 같은 방식 |

**관찰**

- 면적을 결정하는 것은 bitline별 transistor가 아니라 column별 *상태와 제어*
  입니다.
  - LISA와 MIMDRAM은 제어가 전역이라 ~1 %에 머뭅니다.
  - pLUTo와 DRISA는 column별 상태나 logic을 두기 때문에 10–60 %까지
    올라갑니다.
- SA 내부 방식의 비용을 pLUTo Table 5로 추정했습니다. SA 11.40 mm², BSA
  16.7 %에서 역산한 chip 면적 ≈ 68.7 mm²입니다. mask는 row에서 읽어 오므로
  match logic은 제외했습니다.
  - switch + flip-flop: ≈ 6.8 mm² ≈ chip의 10 %
  - switch만 (dynamic latch): ≈ 2.3 mm² ≈ 3–4 %
- mask row 방식은 Ambit, migration-cell row와 비슷한 약 1–3 %(추정)로 볼 수
  있습니다. 다만 mask row와 column 선택적 precharge로 masked write를 구현한
  선행 연구는 찾지 못해, 회로 수준의 선례가 없습니다.

**현실성 순위**

1. mat 단위 분기: 검증되었지만 predicate이 균일할 때만 쓸 수 있습니다.
2. mask row + 선택적 precharge: 면적은 그럴듯합니다. SPICE 수준의 margin,
   coupling, OC 검증이 필요합니다.
3. SA 내부 switch/latch: chip의 3–10 %.
4. bitline별 logic: 34–60 %.

### 4.4 FP ADD에 대한 효과

**현재 dataflow에서 select만 교체한 경우** **[model]** (새 연산을 모두 62 CK로
가정):

| | Select 부분 | ADD 전체 |
|---|---|---|
| E4M3 | 36.7 → 8.8 µs | 73.5 → 45.6 µs (×1.6) |
| E5M2 | 25.7 → 6.8 µs | 58.2 → 39.2 µs |

이득이 mux 단위의 ×7–15보다 훨씬 작은 이유:

- 선택은 ADD의 절반뿐입니다 (Amdahl).
- `case_select` 항은 상수 1과 상수 0이 단순화되므로, 완전한 mux보다 싼 경우가
  많습니다.
- 경우(case)마다 `LDM`과 0 초기화가 추가됩니다.
- predicate decode와 조건부 2의 보수처럼 형태만 다른 multiplexer가 그대로
  남습니다.

**재구성 dataflow(3절)를 masked 하드웨어에서 실행한 경우**

- 모든 결과가 모든 입력 쌍에서 bit-exact입니다 **[exact]**.
- 지연은 **[model]** 기준이며, O3 후처리를 적용했습니다.

| | M = 61 CK | M = 80 CK | M = 100 CK | Peak live row |
|---|---:|---:|---:|---:|
| E4M3 ADD (현재 73.5 µs) | 12.4 µs (×5.95) | 13.5 µs (×5.43) | 14.8 µs (×4.98) | 22 |
| E5M2 ADD (현재 58.2 µs) | 12.3 µs (×4.74) | 13.3 µs (×4.38) | 14.4 µs (×4.05) | 22 |
| E2M1 ADD (현재 27.3 µs) | 5.7 µs (×4.78) | 6.2 µs (×4.43) | 6.6 µs (×4.12) | 15 |

- **Ramulator 교차 확인 (M = 61)**
  - `MCOPY`/`LDM`을 RowCopy로, `LDMN`을 NOT_COPY로 바꿔 재생했습니다(timing만
    확인).
  - E4M3: 분석 12.35 µs vs 시뮬레이션 12.42 µs. E5M2: 12.26 vs 12.33 µs.
  - 차이는 일반적인 Request당 +1 CK입니다.
  - row 식별자는 symbolic이며, repository의 physical lowering은 적용하지
    않았습니다.
- **E4M3 기여 분리**
  - 73.5 → 29.8 µs: 재구성만으로 얻은 것입니다 (3절, 새 하드웨어 없음).
  - 29.8 → 13.5 µs (M = 80): masked write로 얻은 것입니다 (추가 ×2.2).
- **M = 80에서 남은 E4M3 시간**
  - 정규화 19 %, 비교 13 %, swap 13 %, |d| 12 %, significand add 12 %, 지수
    add 12 %, 정렬 10 %.
  - 약 절반이 ripple-carry 덧셈이나 비교입니다. 이것이 다음 병목이며, H3의
    대상입니다 (10절).

## 5. 원래 Kulisch superaccumulator 제안 검토

이 제안의 구조는 다음과 같았습니다.

- bitline마다 W bit carry-save accumulator를 둡니다.
- 피연산자마다 지수값 `k`를 순회하며 `M_k = (E == k)`를 만들고, significand를
  mask합니다.
- `offset(k)` 위치의 `(w_M+1)` bit slice에만 3:2 CSA를 수행합니다.

검토 결과:

- **제안대로는 틀립니다 [exact].**
  - slice 최상위 carry-out이 `ACC_Carry[offset+w_M+1]`에 대기 중인 carry를
    덮어씁니다. E4M3, 피연산자 16개에서 양수만 넣으면 228/300, 부호가 섞이면
    300/300이 틀립니다.
  - 2의 보수 부호 확장도 bit W−1까지 도달해야 하므로, slice 국소 갱신과
    모순됩니다.
  - W−1까지 전파하면 올바르게 됩니다 (0/300).
- **bit-serial PuD에서 CSA는 이득이 없습니다.** 어차피 bit를 직렬로 처리하므로,
  CSA는 accumulator row를 두 배로 늘리고 마지막 W bit 덧셈만 추가합니다.
- **비용이 피연산자당 |K| = 2^w_E에 비례합니다 [model].** 수정한 변형의
  피연산자당 비용은 E4M3 86–139 µs, E5M2 148–336 µs입니다. 현재 ADD는
  72 / 57 µs입니다.
- `K_eff`(쓰이지 않는 지수 건너뛰기)는 데이터에 따른 제어가 필요한데,
  data-oblivious controller에는 그런 기능이 없습니다.
- **기타 누락**
  - subnormal offset: `k=0`은 `offset(1)`을 써야 합니다.
  - W에는 부호와 `ceil(log2 N)` guard bit가 포함되어야 합니다.
  - E5M2 Inf/NaN, E4M3 NaN 처리가 없습니다.
  - 최종 rounding mode가 정해져 있지 않습니다.

## 6. E2M1 관찰

- E2M1 자체로 누산하는 것은 의미가 없습니다.
  - N=16 균일 random code에서 정확한 합의 63 %가 E2M1 최댓값(6)을 넘습니다.
  - 이상적인 RNE saturating FP4 누산조차 lane의 2.9 %에서만 정확합니다.
  - 현재 E2M1 ADD는 0과 subnormal 0.5를 normal로 취급하는데, 이는 비교 계약
    범위 밖입니다.
- E2M1은 조합 회로로 4 bit 정수(0.5 단위)로 decode할 수 있습니다. 그래서
  고정소수점 accumulator에는 지수 loop가 필요 없습니다 **[model]**. 결과는
  정확합니다 **[exact]**.
  - 피연산자당 8.9 µs(N=128)로, E2M1 ADD의 27.3 µs보다 작습니다.
  - decode-곱셈-누산을 합친 연산은 23.8 µs로, MUL+ADD의 34.3 µs보다 작습니다.

## 7. Convert-once Kulisch 설계

Kulisch의 수치 아이디어(정확한 고정소수점 누산, rounding 1회)는 그대로 두고,
현재 GEMV dataflow에 맞게 재구성했습니다.

1. **변환: element당 1회, 모든 lane 병렬**
   - FP8을 `W0 = w_M + k_max + 1` bit(E4M3 19, E5M2 33)의 정확한 2의 보수
     고정소수점으로 바꿉니다.
   - 값은 `X = sig << (e'−1)`이고 `e' = max(e,1)`입니다.
   - 지수 row를 단계 선택 신호로 쓰는 `w_E`단 log shifter로 구현합니다. 각
     bitline이 자기 지수만큼 shift하므로 `k`별 loop가 없습니다.
   - subnormal은 정확하게 변환됩니다. Inf/NaN은 sticky flag와 함께 0으로
     mask됩니다.
   - 이후 지수는 bit 위치로만 표현됩니다.
2. **축약(reduce)**
   - 기존 IntraMatFirst 구조를 씁니다. LC-MOV + ADD 반감 tree로 H개 residual까지
     줄인 뒤, forward GB-MOV fold를 합니다.
   - FP ADD를 2의 보수 정수 ADD로 바꾸고, 그 폭은 level마다 1 bit씩
     늘어납니다.
   - 축약 중에는 정렬, 정규화, predication이 일어나지 않습니다.
3. **마무리(finalize): output당 1회**
   - |x|, log 단계 leading-zero count(`field = (W_n − w_M) − lz`), FP8
     truncation, 최소 normal 미만은 FTZ, 최댓값 초과는 saturation.
   - 현재 경계에서는 host가 H개 residual을 W bit 정수로 받아 마무리합니다.
   - PuD 회로로 마무리하면 E4M3 ≈110–130 µs, E5M2 ≈190–215 µs입니다
     **[model]**.

**정확성**

- 변환 + 16-leaf 정수 tree + finalize는 E4M3와 E5M2에서 scalar reference와
  bit-exact입니다 (각 4,096 random lane) **[exact]**.
- 생성한 GEMV trace(8절)는 N = 128, 200(2의 거듭제곱 아님), 1024(multi-mat)에서
  PuD MUL 곱들의 정확한 정수 합을 재현합니다 **[exact]**.

**정확도**: 값 `FP8(N(0,1))`, N=128, 정확한 합 대비 상대 오차의 median / p95입니다.

| | E4M3 | E5M2 |
|---|---|---|
| 현재 tree | 0.126 / 1.000 | 0.227 / 1.543 |
| Convert-once Kulisch | 0.042 / 0.093 | 0.079 / 0.171 |

- 현재 tree는 bounded alignment 범위 밖의 작은 피연산자를 잃습니다.
- Kulisch의 오차는 마지막 FP8 truncation에서만 생깁니다.

## 8. Convert-once Kulisch의 Ramulator 평가

**방법**

- 프로토타입 생성기는 repository의 DDR4 output placement, operation lowering,
  trace 형식, 그리고
  [`experiments/pud_gemv_baseline.py`](../../../../experiments/pud_gemv_baseline.py)의
  canonical 구성을 재사용합니다.
- 이 harness는 baseline에서 해당 runner의 controller cycle과 reduction cycle을
  정확히 재현합니다.
- 지연은 PuD in-memory 단계만 포함합니다.
  - baseline과 마찬가지로 GPU x 복제, readout, host residual folding은 timing
    경계 밖입니다.
  - Kulisch residual은 8 bit가 아니라 W bit(24–41 row)입니다.

Reduction 단계(MUL 이후)와 controller 전체 시간, IntraMatFirst baseline →
convert-once Kulisch **[sim]**:

| 형식 | N | M | Reduction | 전체 | MOV request | Row / output / mat |
|---|---:|---:|---|---|---|---|
| E4M3 | 128 | 1 | 394 → 143 µs (×0.36) | ×0.39 | 248 → 615 | 64 → 110 |
| E4M3 | 128 | 16 | 434 → 153 µs (×0.35) | ×0.38 | 3,968 → 9,840 | 64 → 110 |
| E4M3 | 512 | 1 | 625 → 369 µs (×0.59) | ×0.60 | 1,016 → 2,533 | 64 → 116 |
| E4M3 | 512 | 16 | 681 → 383 µs (×0.56) | ×0.58 | | |
| E4M3 | 2048 | 1 | 847 → 401 µs (×0.47) | ×0.48 | 1,040 → 2,614 | 64 → 125 |
| E4M3 | 2048 | 16 | 927 → 419 µs (×0.45) | ×0.46 | | |
| E5M2 | 128 | 1 | 318 → 236 µs (×0.74) | ×0.76 | 248 → 1,049 | 59 → 147 |
| E5M2 | 128 | 16 | 348 → 252 µs (×0.72) | ×0.74 | | |
| E5M2 | 512 | 1 | 518 → 618 µs (×1.19) | ×1.19 | 1,016 → 4,311 | 59 → 153 |
| E5M2 | 512 | 16 | 561 → 641 µs (×1.14) | ×1.14 | | |
| E5M2 | 2048 | 1 | 694 → 666 µs (×0.96) | ×0.96 | 1,040 → 4,434 | 59 → 162 |
| E5M2 | 2048 | 16 | 753 → 695 µs (×0.92) | ×0.92 | | |

결과:

- E4M3는 reduction 지연이 ×0.35–0.59로 줄어듭니다.
  - tree level마다 73.5 µs FP ADD가 ≈6–8 µs 정수 ADD로 바뀝니다.
  - 변환은 한 번에 ≈40 µs가 듭니다.
- Kulisch에서는 데이터 이동이 지배적인 비용이 됩니다.
  - 이동 Request 하나는 H = 4개 위치의 1 bit를 옮기므로, L개 element 조각을
    옮기는 데 `(L/H)·w`개 Request가 듭니다.
  - Kulisch는 8 row가 아니라 19–41 row를 옮깁니다.
  - 그래서 넓은 초기 level(한 mat 안의 N = 512)이 가장 적게 이득을 봅니다.
- E5M2(W0 = 33)는 N = 128에서만 이득이 있고, N = 512에서는 손해입니다.
- footprint가 output당, mat당 59–64 row에서 110–162 row로 늘어납니다(W row
  workspace 3개). 그만큼 배치 용량이 줄어듭니다.

## 9. LNS front end를 쓴 Kulisch (LogFlex)

- LNS에서는 MUL이 고정소수점 덧셈이 됩니다. FP8 MUL 18.1 µs 대비 3.4 µs입니다
  **[model]**.
- 직접 LNS ADD를 하려면 Gaussian logarithm lookup이 필요합니다.
  - SIMD PuD에서 lookup은 minterm decode + OR가 되므로, 결국 다시
    predication입니다.
  - 논문의 LUT 크기로는 202 µs, LUT를 줄이면 73.9 µs입니다.
  - 직접 LNS GEMV tree는 현재 tree의 ×2.53입니다.
- LNS MUL + 선형 Kulisch 누산의 hybrid는 ×0.40으로, FP Kulisch(×0.39)와
  비슷합니다.
- 따라서 LNS는 FP 누산 문제를 없애 주지 않습니다.

## 10. Convert-once Kulisch를 위한 가상 회로 변경 **[hyp]**

현재 primitive로 구현한 convert-once Kulisch의 지연 구성 (E4M3):

- 변환 40.5 µs (RowCopy 65 %, multiplexer 내부 34 %)
- 정수 ADD level당 6.4 µs
- PuD finalize 118 µs (RowCopy 68 %, multiplexer 56 %)
- 이동 67 µs (N=128)

새 연산은 각각 single-destination RowCopy 1회(61 CK)로 비용을 매겼습니다. 이
비용과 물리적 실현 가능성은 검증되지 않은 가정입니다.

| 변경 | 대상 | E4M3 N=128, host finalize | E5M2 N=128, host finalize |
|---|---|---:|---:|
| 없음 | — | 143 µs (현재 tree 대비 ×0.36) | 235 µs (×0.74) |
| H1 non-destructive MAJ/NOT | 보호용 RowCopy | ×0.27 | ×0.56 |
| H2 masked RowCopy (4절) | multiplexer | ×0.33 | ×0.69 |
| H3 carry-latch bit-serial add | 정수 ADD | ×0.29 | ×0.59 |
| H4 row-buffer column shift | 이동 | ×0.21 | ×0.41 |
| H1+H2+H4 | | ×0.11 | ×0.23 |

- H1과 H2는 FP ADD baseline도 빠르게 합니다(H2는 4.4절 참고). 그래서 같은
  조건끼리 비교하면 격차는 표보다 작습니다.
- H4는 폭이 넓은 Kulisch 데이터에 유리합니다.
  - 한 번의 연산으로 2^k column shift가 가능하다고 가정했습니다.
  - 이웃 column으로만 shift할 수 있다면, 이웃 우선 pairing 순서가 필요하고
    N=128에서 row당 최대 31회 shift가 듭니다.
- H1이 가장 침습적입니다. charge sharing은 원리상 source cell을 파괴하므로,
  non-destructive MAJ에는 cell 변경이나 격리 회로가 필요합니다.

## 11. 개선한 FP ADD를 쓴 tree GEMV

**방법**

- 8절과 같은 DDR4 IntraMatFirst GEMV trace를 사용합니다.
  - 이 reduction은 accepted inter-column tree입니다.
  - 부분합이 bitline 사이(LC-MOV)와 mat 사이(GB-MOV)로 이동합니다.
  - tree의 각 level에서 FP ADD를 한 번 수행합니다.
- 각 FP ADD block을 2–4절의 변형으로 바꿨습니다. placement, MUL, movement
  등 나머지는 그대로입니다.
- masked primitive는 timing만 맞춘 대체 명령으로 Ramulator에 넣었습니다.
  - `MCOPY`/`LDM`은 RowCopy(61 CK)로, `LDMN`은 NOT_COPY로 넣었습니다.
  - MCOPY = 80, 100 CK인 경우는 critical chain의 `MCOPY`마다
    `(MCOPY − 61)` CK를 분석적으로 더했습니다.
- 두 가지 지표를 보고합니다.
  - *Reduction*: MUL 이후부터 residual이 확정될 때까지의 시간입니다.
  - *Controller total*: MUL을 포함한 PuD trace 전체 시간입니다. MUL은
    바뀌지 않으며, M = 1에서 18.1 µs, M = 16에서 20.3 µs입니다.

Reduction 지연(µs)과 baseline 대비 비율 **[sim]**:

| 형식 | N | M | Baseline | O1+O2+O3 | 재구성, 새 HW 없음 | Masked, MCOPY = 61 / 80 / 100 CK | Controller total, masked (61) |
|---|---:|---:|---:|---:|---:|---:|---:|
| E4M3 | 128 | 1 | 394 | 217 (×0.55) | 176 (×0.45) | 89 / 95 / 101 (×0.23–0.26) | ×0.26 |
| E4M3 | 128 | 16 | 433 | 235 (×0.54) | 190 (×0.44) | 96 / 102 / 108 (×0.22–0.25) | ×0.26 |
| E4M3 | 512 | 1 | 625 | 376 (×0.60) | 319 (×0.51) | 198 / 206 / 215 (×0.32–0.34) | ×0.34 |
| E4M3 | 512 | 16 | 681 | 403 (×0.59) | 339 (×0.50) | 209 / 217 / 226 (×0.31–0.33) | ×0.33 |
| E4M3 | 2048 | 1 | 847 | 492 (×0.58) | 410 (×0.48) | 237 / 248 / 261 (×0.28–0.31) | ×0.29 |
| E4M3 | 2048 | 16 | 927 | 529 (×0.57) | 438 (×0.47) | 252 / 264 / 276 (×0.27–0.30) | ×0.29 |
| E5M2 | 128 | 1 | 318 | 197 (×0.62) | 161 (×0.51) | 89 / 94 / 99 (×0.28–0.31) | ×0.32 |
| E5M2 | 128 | 16 | 348 | 213 (×0.61) | 174 (×0.50) | 96 / 102 / 107 (×0.28–0.31) | ×0.32 |
| E5M2 | 512 | 1 | 518 | 349 (×0.67) | 299 (×0.58) | 197 / 204 / 212 (×0.38–0.41) | ×0.40 |
| E5M2 | 512 | 16 | 561 | 373 (×0.66) | 318 (×0.57) | 209 / 217 / 224 (×0.37–0.40) | ×0.40 |
| E5M2 | 2048 | 1 | 694 | 453 (×0.65) | 381 (×0.55) | 236 / 246 / 257 (×0.34–0.37) | ×0.36 |
| E5M2 | 2048 | 16 | 753 | 485 (×0.64) | 407 (×0.54) | 252 / 263 / 274 (×0.34–0.36) | ×0.35 |

관찰:

- tree 전체의 향상은 FP ADD 하나의 향상(×5–6, 4.4절)보다 작습니다.
  - movement와 fold는 바뀌지 않습니다.
  - masked ADD에서 critical chain의 ADD는 reduction의 약 40–70 %만
    차지합니다. 나머지 약 30–60 %는 주로 movement이며, N이 클수록 비중이
    커집니다.
- 현재 primitive의 convert-once Kulisch(8절)보다 masked FP tree가 빠릅니다.
  E4M3 N = 128 reduction이 143 µs 대신 89–101 µs입니다. 대신 FP8 tree의
  수치 특성을 그대로 가지므로 정확도는 낮습니다(7절).
- "재구성, 새 HW 없음" 행은 3절의 copy 최적화 정정 이후 다시 측정했고,
  최적화한 ADD trace는 exact합니다.

## 12. Column 내부 누산

11절은 accepted inter-column tree를 유지합니다. 이 절은 각 bitline이 dot
product 전체에 걸쳐 output 하나를 누산하는 대안을 평가합니다. 이 대안은
accepted placement가 아닙니다(15절).

**방법 (프로토타입 layout이며 프로젝트 결정이 아님)**

- lane `i`가 output `y_i`를 담습니다.
  - 각 `j`에 대해 row group `A[:, j]`는 lane `i`에 `A[i, j]`를 담습니다.
  - `x_j`는 모든 lane에 복제합니다.
  - 둘 다 미리 배치합니다. baseline과 마찬가지로 placement와 x 복제는
    timing 경계 밖입니다.
- Request 하나가 chip의 16개 mat에 걸치므로, chain 하나는 chip당
  16 × 512 = 8,192 lane입니다. bank마다 chain 하나를 돌립니다.
- Chain 구성:
  - FP: `acc = MUL(A_0, x_0)`로 시작하고, `j ≥ 1`이면
    `acc = ADD(acc, MUL(A_j, x_j))`입니다.
  - Kulisch: W bit accumulator로 `acc += sext(CONVERT(MUL(A_j, x_j)))`를
    수행합니다. `W = w_mag + 1 + ceil(log2 N)`이며, N = 128 / 2048에서
    E4M3는 26 / 30, E5M2는 40 / 44입니다. 최종 결과는 host가 finalize합니다.
- inter-column movement도, residual fold도 없습니다.
- timing은 canonical 구성의 Ramulator 결과입니다. chain은 `j`당 block이
  반복되는 구조라서, J = 16과 J = 32를 시뮬레이션하고 그 차이로 `j`당 비용을
  구했습니다. 선형성은 확인했습니다.
- 병렬성
  - 16개 bank를 병렬로 돌리면 bank 하나일 때보다 약 10 % 늘어납니다
    (command bus 경합).
  - rank의 chip들은 같은 명령을 받으므로 완전히 겹칩니다.
  - 따라서 rank 하나는 wave마다 8 chip × 8,192 × 16 bank = 1,048,576 lane을
    처리합니다.
- **Masked Kulisch step**
  - 변환은 masked log shifter를 씁니다.
  - 음수 곱의 2의 보수 `+1`을 누산 add의 carry-in으로 합쳤습니다.
  - W마다 256개 곱 byte × 64개 무작위 accumulator 값 전부에서
    bit-exact입니다 **[exact]**.

`j`당 비용(MUL + 누산), µs **[sim]** (masked는 대체 명령 + MCOPY 비용 분석
보정):

| 누산 방식 | E4M3 | E5M2 |
|---|---:|---:|
| FP, 현재 ADD | 91.6 | 76.4 |
| FP, O1+O2+O3 | 56.0 | 52.3 |
| FP, 재구성 (새 HW 없음) | 47.9 | 45.1 |
| FP, masked, MCOPY = 61 / 80 / 100 CK | 30.5 / 31.7 / 32.9 | 30.6 / 31.6 / 32.7 |
| Kulisch, 현재 primitive (W 범위) | 67.0–68.3 | 95.2–96.4 |
| Kulisch, 재구성 (새 HW 없음) | 54.2–55.3 | 74.4–75.6 |
| Kulisch, masked, MCOPY = 61 CK | 34.0–35.1 | 42.6–43.7 |
| Kulisch, masked, MCOPY = 80 CK | 35.2–36.3 | 44.5–45.6 |
| Kulisch, masked, MCOPY = 100 CK | 36.5–37.6 | 46.4–47.6 |

**순차 FP 누산의 정확도**: 정확한 합 대비 상대 오차(median / p95)입니다.
값은 `FP8(N(0,1))`, N = 128이며, 생성기 ADD를 기능 실행했습니다
**[exact]**.

| | E4M3 | E5M2 |
|---|---|---|
| 순차 FP (column 내부) | 0.282 / 2.457 | 0.447 / 5.465 |
| 현재 tree (7절) | 0.126 / 1.000 | 0.227 / 1.543 |
| Convert-once Kulisch (7절) | 0.042 / 0.093 | 0.079 / 0.171 |

관찰:

- column 내부 누산은 movement를 없앱니다. 지연은 wave당 `N × t_j`이고,
  rank당 약 100만 개 output을 동시에 처리합니다. 즉 지연이 아니라 처리량을
  위한 layout입니다.
- 순차 FP8 누산은 정확도가 가장 낮습니다. accumulator가 커지면 이후의 작은
  곱이 제한된 정렬 window 밖으로 밀려나 사라집니다.
- E4M3에서 masked Kulisch는 masked FP와 약 10 % 차이입니다(`j`당 34.0 vs
  30.5 µs). 그러면서도 최종 rounding 전까지는 exact합니다. E5M2는 W가
  40–44 bit라서 약 40 % 더 비쌉니다.
- 새 하드웨어가 없으면 재구성 FP chain(47.9 µs)이 가장 빠르고, E4M3
  Kulisch는 그보다 13–15 % 느립니다.

## 13. CPU, GPU 대비 시스템 수준 추정 **[est]**

이 절은 column 내부 masked 설계가 FP8 GEMV에서 host 프로세서와 경쟁할 수
있는지 추정합니다. parametric 모델이며(`experiments/fp_accumulation/ridge.py`),
Ramulator에서 온 값은 DDR4 `t_j`뿐입니다.

**가정**

- **device당 PuD 처리량** = lane 수 × command bus 계수 / (`t_j` × 1.19).
  1.19는 복제한 x row를 DRAM 안에서 상수 RowCopy로 만드는 비용입니다.

  | Device | lane 수 | command bus 계수 | `t_j` (masked Kulisch, E4M3) |
  |---|---:|---:|---|
  | DDR4-2400 rank (1 channel) | 1.05 M | 0.91 (측정: 16 bank의 +10 %) | 34.0 µs **[sim]** |
  | GDDR7 x32 device (4 channel) | 1.05 M | 0.95 (가정) | 36.7 µs (DDR4 × 1.08) |
  | HBM3 8-high stack (16 channel) | 8.4 M | 0.30 (추론: row command bus 하나를 64 bank가 공유하면 약 19개 bank만 동시에 동작) | 35.7 µs (DDR4 × 1.05) |

  - GDDR7/HBM3의 `t_j`는 accepted timing binding의 primitive 지연 비율로
    DDR4 값을 환산한 것입니다. 시뮬레이션하지 않았습니다.
- **에너지**: bit-activation당 0.122 pJ입니다. DDR4 IDD0에서 유도했고 모든
  표준에 같게 적용했습니다(±2배 불확실).
  - masked Kulisch 116 pJ/MAC, masked FP 105 pJ/MAC, 현재 FP ADD
    309 pJ/MAC가 됩니다.
  - accepted 에너지 모델이 아닙니다.
- **전력**
  - device당 background 전력: DDR4 rank 0.4 W, GDDR7 device 0.3 W, HBM3
    stack 2.0 W.
  - device당 전력 상한(선택): 2.4 / 2.5 / 20 W. 상한 없음(nocap)과 상한
    적용(cap) 두 경우를 보고합니다.
  - PuD 시스템에는 50 W orchestration host가 포함됩니다.
- **비교 시스템**: FP8 GEMV는 memory-bound이므로 처리량을 실효 대역폭 ×
  1 MAC/byte로 잡았습니다.

  | 시스템 | 처리량 | 전력 |
  |---|---:|---:|
  | CPU, DDR4-2400 8 channel (peak의 80 %) | 123 GMAC/s | 280 W |
  | CPU, DDR5-4800 12 channel (peak의 80 %) | 369 GMAC/s | 400 W |
  | RTX 5090, GDDR7 (peak의 85 %) | 1,523 GMAC/s | 450 W |
  | H100 SXM, HBM3 (peak의 85 %) | 2,848 GMAC/s | 600 W |

**device당 성능 (masked Kulisch)**: 마지막 열은 같은 device를 외부 대역폭의
80 %로 읽는 host(1 MAC/byte)와 비교한 값입니다.

| Device | PuD 처리량 (nocap / cap) | 전력 | 같은 device를 읽는 host | PuD / host |
|---|---:|---:|---:|---:|
| DDR4 rank | 23.6 / 17.2 GMAC/s | 3.14 / 2.40 W | 15.4 GMAC/s | ×1.54 / ×1.12 |
| GDDR7 device | 22.8 / 18.9 GMAC/s | 2.95 / 2.50 W | 102 GMAC/s | ×0.22 / ×0.18 |
| HBM3 stack | 59.2 GMAC/s (상한 이내) | 8.88 W | 655 GMAC/s | ×0.09 |

- device당 PuD 처리량은 표준과 무관하게 비슷합니다. primitive 지연(ns)이
  거의 같고, device당 lane 수도 약 1 M입니다. HBM3는 lane이 8.4 M이지만
  30 %만 구동할 수 있습니다.
- host 처리량은 device당 외부 대역폭에 비례합니다. 그래서 그 대역폭이 가장
  작은 DDR4에서만 PuD가 앞섭니다.
- channel이나 device를 늘리면 PuD와 host가 똑같이 늘어납니다. 따라서
  **같은 메모리 기준 비율은 channel 수가 아니라 DRAM 표준에 의해
  결정됩니다.**
- 같은 메모리 예시: DDR4 8 channel, channel당 rank 1개인 CPU와 비교하면
  PuD는 138–189 GMAC/s로 처리량이 CPU의 ×1.1–1.5입니다. 50 W host를
  포함한 효율은 2.0–2.5 GMAC/J로 CPU의 ×4.5–5.7입니다.

**Ridge ① — 같은 메모리 기준 동률**: 같은 device를 읽는 host와 PuD가 같아지는
최대 `t_j`입니다.

| Base DRAM | 필요한 `t_j` | Masked Kulisch `t_j` | 차이 |
|---|---:|---:|---|
| DDR4 | ≤ 52.2 µs | 34.0 µs | 달성. 현재 FP chain(91.6 µs)은 미달 |
| GDDR7 | ≤ 8.2 µs | 36.7 µs | ×4.5 |
| HBM3 | ≤ 3.2 µs (command bus 계수 1.0이면 10.8 µs) | 35.7 µs | ×11 (×3.3) |

따라서 GDDR7이나 HBM3에서는 `j`당 연산을 4–11배 줄이거나, HBM3의 공유
command bus 병목을 풀어야 합니다(예: 여러 bank에 broadcast하는 명령).

**Ridge ② — 고정된 시스템을 따라잡는 데 필요한 device 수** (masked Kulisch,
E4M3, nocap / cap):

| 비교 대상 | DDR4 rank | GDDR7 device | HBM3 stack | 비교 대상이 실제로 가진 device |
|---|---:|---:|---:|---|
| CPU, DDR4 8 channel | 5.2 / 7.1 | 5.4 / 6.5 | 2.1 | rank 8–16개 |
| CPU, DDR5 12 channel | 15.6 / 21.4 | 16.2 / 19.5 | 6.2 | — |
| RTX 5090 | 65 / 89 | 67 / 80 | 26 | GDDR7 16개 (PuD ×0.20–0.24) |
| H100 | 121 / 165 | 125 / 150 | 48 | HBM3 5 stack (PuD ×0.10) |

**Ridge ③ — 에너지 효율**

- device가 N개이면 시스템 효율은 `N·T_dev / (N·P_dev + P_host)`입니다.
- N이 커지면 host 몫이 사라져서 효율이 점근선 `T_dev / P_dev`에 다가갑니다.
  P_dev에는 background 전력이 포함됩니다.
- 이 점근선이 비교 대상의 효율보다 위에 있을 때만 PuD가 효율로 앞설 수
  있습니다. 아래에 있으면 device를 아무리 늘려도 넘지 못합니다.

| 설계 (DDR4 rank, nocap) | 동작 에너지 | 점근선 `T_dev / P_dev` | CPU 8ch / RTX 5090 / H100 효율과 같아지는 rank 수 |
|---|---:|---:|---|
| Masked Kulisch | 116 pJ/MAC | 7.5 GMAC/J (≈133 pJ/MAC) | 1.0 / 13 / 27 (cap: 1.4 / 19 / 41) |
| Masked FP | 105 pJ/MAC | 8.3 GMAC/J | 0.9 / 11 / 21 |
| 현재 FP ADD | 309 pJ/MAC | 2.8 GMAC/J | 3.0 / 불가 / 불가 |

- 비교 대상 효율: CPU DDR4 8ch 0.44 GMAC/J, CPU DDR5 12ch 0.92 GMAC/J,
  RTX 5090 3.38 GMAC/J, H100 4.75 GMAC/J.
- masked Kulisch의 다른 점근선: GDDR7 7.7, HBM3 6.7 GMAC/J. 효율이 같아지는
  device 수는 RTX 5090 대비 GDDR7 13–16개, H100 대비 HBM3 14개입니다.

**Ridge ④ — 단일 4096 × 4096 GEMV 지연** (DDR4, masked Kulisch, CPU도 같은
channel 수):

| Channel 수 C | 1 | 2 | 4 | 8 | 16 | 32 | 64 |
|---|---:|---:|---:|---:|---:|---:|---:|
| PuD (ms) | 0.90 | 0.54 | 0.36 | 0.26 | 0.18 | 0.13 | 0.09 |
| CPU (ms) | 1.09 | 0.55 | 0.27 | 0.14 | 0.07 | 0.03 | 0.02 |
| PuD speedup | ×1.21 | ×1.01 | ×0.75 | ×0.53 | ×0.37 | ×0.27 | ×0.19 |

- output 4,096개로는 rank의 1 M lane 중 일부만 채웁니다. lane을 더 쓰려면
  N을 S개 조각으로 나누고, 각 조각의 W bit 부분합을 읽어 host가 fold해야
  합니다.
- 그러면 readout이 지배합니다. 최적 S는 연산과 readout의 균형점이므로 PuD
  지연은 1/√C로 줄고, CPU는 1/C로 줄어듭니다.
- ridge는 약 2 channel입니다. 이를 옮기려면 readout 전에 DRAM 안에서
  부분합을 먼저 줄여야 합니다.

**정리**

- PuD가 경쟁력을 갖는 곳은 외부 대역폭이 작은 DDR 계열 메모리이고, lane을
  채울 만큼 독립 output이 많은 처리량 위주 workload입니다.
- GPU급 처리량에는 DDR4 rank 약 120–165개가 필요합니다.
- base DRAM을 GDDR7이나 HBM3로 바꾸면 PuD는 그대로인데 host만 훨씬
  빨라집니다. 따라서 `j`당 연산도 4–11배 짧아질 때만 도움이 됩니다.

## 14. Fidelity 한계와 미해결 사항

- **시뮬레이션 범위**
  - DDR4만 시뮬레이션했습니다: IntraMatFirst tree(8절, 11절)와 column 내부
    chain(12절). InterMatFirst, GDDR7/HBM3, packed placement는 하지
    않았습니다.
  - column 내부 j당 비용은 J = 16과 J = 32 chain에서 선형으로 외삽했습니다.
    lane 수와 병렬성은 16개 bank 모두에서 row 전체를 쓴다고 가정합니다.
  - multi-mat Kulisch trace는 domain마다 mat 전체가 필요합니다(로컬 폭이
    같아야 함). multi-domain output(N > 8,192)은 생성하지 않았습니다.
  - end-to-end GEMV 지연(x 복제, 넓어진 residual의 readout, host finalize)은
    모델링하지 않았습니다. 이는 accepted 경계와 일치합니다.
- **masked-write 결과 (4.4절, 11절, 12절)**
  - `MCOPY`/`LDM`/`LDMN` 비용은 가정입니다.
  - Ramulator에서는 RowCopy/NOT_COPY로 대신 재생했습니다.
  - 물리적 row 할당은 확인하지 않았습니다.
  - 4.2절의 회로는 SPICE나 실리콘으로 검증되지 않았습니다.
- **시스템 추정 (13절)**
  - GDDR7/HBM3의 `t_j`는 DDR4 값을 환산한 것이고 시뮬레이션하지
    않았습니다.
  - HBM3 command bus 계수 0.30은 timing 규칙에서 추론한 값입니다. 1.0이면
    HBM3의 PuD/host 비율이 약 ×0.3까지 올라갑니다.
  - bit-activation당 에너지(±2배), background 전력, 전력 상한, tFAW는
    가정입니다. accepted PuD 에너지 모델은 없습니다.
  - CPU/GPU 처리량은 이상적인 memory-bound streaming을 가정했습니다.
  - 위 항목은 결과를 크게 움직이는 순서로 나열했습니다.
- **문헌**: [lit] 면적 수치는 모델 추정치이고, DRISA의 비교 기준은 확인되지
  않았습니다.
- **수치 형식**: E5M2 범위 축소(텐서별 지수 window)와 최종 출력 형식(FP8인지
  더 넓은 형식인지)은 미정입니다.

## 15. Decision gates

어떤 대안이든 채택하려면, accepted authority를 바꾸는 명시적 결정이
필요합니다.

- **O1, O2, 재구성 dataflow(3절)**
  - golden FP ADD program과 그 PRADA 출처를 바꿉니다.
  - 기존 primitive만 사용합니다.
- **O3**
  - [physical lowering decision](../../decisions/pud-operation-physical-lowering.md)과
    충돌합니다. 이 결정은 terminal export RowCopy만 제거를 허용합니다.
- **Convert-once Kulisch**
  - [GEMV/GEMM workload decision](../../decisions/pud-gemv-gemm-workload.md)
    ("GEMV composes the existing MUL and ADD")과 충돌합니다.
  - GEMV 수치 동작이 바뀝니다(정확한 누산, truncation 1회).
  - operation profile이 추가됩니다(변환, W bit 정수 ADD, finalize).
  - residual readout 폭이 넓어집니다.
- **Column 내부 누산(12절)**
  - GEMV placement와 reduction 구조가 다릅니다. accepted
    [GEMV/GEMM workload decision](../../decisions/pud-gemv-gemm-workload.md)은
    InterMatFirst/IntraMatFirst inter-column tree를 정의합니다.
  - 채택하려면 placement와 x 복제에 대한 결정, 그리고 W bit Kulisch 결과의
    readout과 finalize 경계에 대한 결정이 필요합니다.
- **에너지와 시스템 비교(13절)**
  - 아직 결정되지 않은 에너지 모델에 의존합니다.
- **Masked write(`LDM`/`LDMN`/`MCOPY`)와 H1, H3, H4**
  - 새로운 timing을 가진 새 PuD 명령입니다.
  - 참고 자료, 회로 수준 검증, 새로운 모델링 결정이 필요합니다.
