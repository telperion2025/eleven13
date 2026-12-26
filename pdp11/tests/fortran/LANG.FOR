C     STATEMENTS AND EXPRESSIONS
      INTEGER A(3,4),B(12),FACT
      LOGICAL P,Q
      LOGICAL*1 S(6)
      REAL M(2,2)
      COMMON /BLK/ C1,I1,Z(5)
      COMMON XX,NN
      EQUIVALENCE (A(1,1),B(1)),(RR,IR)
      EXTERNAL FUNC,SIN
      DATA M/1.,2.,3.,4./,S/'A','B','C','D','E',0/
      F(X,Y)=X*2.+Y
      G(I)=F(FLOAT(I),1.)
      DO 10 I=1,3
      DO 10 J=1,4
10    A(I,J)=10*I+J
      TYPE 20,A
20    FORMAT(1X,12I5)
      TYPE 20,B(5),A(2,2),B(12)
      K=0
      DO 30 I=10,1,-3
30    K=K+I
      TYPE *,'SUM',K,' AFTER',I
      I=2
40    GO TO (50,60,70),I
      TYPE *,'FELL THROUGH'
      GO TO 80
50    TYPE *,'FIFTY'
60    TYPE *,'SIXTY'
      I=3
      GO TO 40
70    TYPE *,'SEVENTY'
      I=4
      GO TO 40
80    ASSIGN 90 TO L
      GO TO L,(80,90)
90    IF(I-4) 91,92,93
91    TYPE *,'LESS'
92    TYPE *,'EQUAL'
      GO TO 94
93    TYPE *,'MORE'
94    P=.TRUE.
      Q=I.GT.3.AND..NOT.(K.EQ.0.OR.K.LT.-5)
      IF(P.AND.Q) TYPE *,'BOTH'
      IF(P.XOR.Q) TYPE *,'XOR WRONG'
      IF(1.5.LT.C1.OR.RR.NE.RR) TYPE *,'WRONG'
      TYPE *,F(1.5,.25),G(3)
      C1=2.5
      I1=7
      XX=1.25
      NN=-3
      CALL SUB(A,3,4,ISUM,Z)
      TYPE *,ISUM,Z(1),Z(5),C1,I1
      TYPE *,FACT(7),FUNC(2.),APPLY(FUNC,3.),APPLY(SIN,0.5)
      TYPE *,2**10,(-2)**3,2.**(-2),1.5**3,2.**.5,7/2,-7/2,MOD(-7,3)
      TYPE *,I*3-4*(K-1)/2,-I**2,IABS(-4),AMAX1(1.,3.,2.),MIN0(4,2,9)
      TYPE 95,S
95    FORMAT(1X,5A1,A1)
      TYPE *,M,"101,'QUOTE''S',A(3,4).AND.7
      X=1
      J=2.99
      J=J+.5
      TYPE *,X,J,IFIX(-2.7),INT(3.9),SIGN(3.,-1.),ISIGN(-3,1),DIM(3.,1.)
      TYPE *,AINT(-1234.75),AMOD(7.5,2.),ATAN2(1.,-1.),TANH(.5),
     1 ALOG10(1000.)
      STOP 'DONE'
      END
      SUBROUTINE SUB(IA,M,N,ISUM,Z)
      INTEGER IA(M,N)
      DIMENSION Z(1)
      COMMON /BLK/ C1,I1,ZZ(5)
      COMMON XX,NN
      ISUM=0
      DO 10 I=1,M
      DO 10 J=1,N
10    ISUM=ISUM+IA(I,J)
      Z(1)=XX+NN
      ZZ(5)=C1*I1
      C1=C1+1.
      I1=I1-1
      RETURN
      END
      FUNCTION FUNC(X)
      FUNC=X*X+1.
      RETURN
      END
      FUNCTION APPLY(F,X)
      APPLY=F(X)
      END
      INTEGER FUNCTION FACT(N)
      FACT=1
      IF(N.LE.1) RETURN
      DO 10 I=2,N
10    FACT=FACT*I
      RETURN
      END
